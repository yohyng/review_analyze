"""分析レポートに渡すデータの組み立て（bundle）。

build_bundle() が DB とスコア行列から、スライド描画に必要な値を一括で作る:
KPI・比較母数と順位・各観点のスコアと基準値・体験評価マッピング・月次推移と
変化点・代表口コミ・課題と打ち手。

描画そのものは src/slides.py が担当する（デザインの正は
docs/design/slide_p03..p12.png ＝ 20260726_VoiceBAUM_v1.pdf の p3〜p12）。
LLM を使う部分（変化点の要因・代表口コミ・企画仮説）は引数で受け取り、
渡されなければ決定論的なフォールバックを使う。
"""
from __future__ import annotations

import base64
import sqlite3
from datetime import date
from typing import Optional

from . import (analysis, config, db, discussion, text_analysis, timeline,
               topic_score, voices)

# ═══════════════════════════════════════════════════════════════════════════
# Data bundle
# ═══════════════════════════════════════════════════════════════════════════
def _reliability(conn, target: str) -> dict | None:
    """有効件数と信頼区間。取れなければ None（レポートは従来どおり出る）。"""
    try:
        from . import reliability  # noqa: PLC0415

        a = reliability.assess(conn, target)
        f, iv = a.funnel, a.intervals
        return {
            "total": f.total, "with_text": f.with_text, "japanese": f.japanese,
            "usable": f.usable, "sentences": f.sentences,
            "empty": f.empty, "symbols": f.symbols, "foreign": f.foreign,
            "short": f.short, "mixed": f.mixed,
            "language_mix": f.language_mix(),
            "usable_rate": f.usable_rate, "foreign_rate": f.foreign_rate,
            "small_sample": a.small_sample,
            "rating_mean": iv.rating_mean,
            "rating_lo": iv.rating_lo, "rating_hi": iv.rating_hi,
            "pos_rate": iv.pos_rate,
            "pos_lo": iv.pos_lo, "pos_hi": iv.pos_hi,
            "n_rated": iv.n_rated,
            "flags": [{"key": x.key, "level": x.level, "text": x.text}
                      for x in a.flags],
        }
    except Exception:
        return None


def _category_scores(target: str, valid: dict) -> list:
    """カテゴリ別のスコアと順位。比較母集団は**値を持つ施設だけ**。

    valid は {施設名: TopicScoreResult}。失敗しても空で返す
    （カテゴリ別はページの付加情報で、レポート全体を止める理由にならない）。
    """
    try:
        from . import categories as _cat  # noqa: PLC0415

        matrix = {n: {t.name: t.sentiment_100 for t in r.topics}
                  for n, r in valid.items()}
        return _cat.assess(target, matrix)
    except Exception:
        return []


# slide_summary の列 → bundle のキー。JSON 列は空のときの既定値も持つ。
#   **ここを削ると画面から文章が消える。** 以前 headline/body/bullets の
#   3つしか読んでおらず、スライド2（全体評価・カテゴリ別）、3詳細（競合別
#   差分）、5詳細（マトリクス）、8（未来像）の生成文がアプリ経路では
#   一度も表示されていなかった（2026-11-29 に発覚）。
#   slide_summary に列を足したら、必ずここにも足すこと。
_SUMMARY_TEXT_COLS = (("headline", "headline"), ("body", "body"),
                      ("overall_text", "overall"))
_SUMMARY_JSON_COLS = (("bullets_json", "bullets", list),
                      ("categories_json", "categories", dict),
                      ("peers_json", "peers", list),
                      ("matrix_json", "matrix", dict),
                      ("plans_json", "plans", list),
                      ("foundation_json", "foundation", list),
                      ("data_json", "data", dict))


def _slide_summaries(conn, target: str) -> dict:
    """スライド名 → 生成済みの文章ひとそろい。無ければ空の辞書。**通信しない**。"""
    import json as _json

    cols = ["slide"] + [c for c, _ in _SUMMARY_TEXT_COLS] \
        + [c for c, _, _ in _SUMMARY_JSON_COLS]
    try:
        from . import slide_summary  # noqa: PLC0415

        rows = conn.execute(
            "SELECT " + ", ".join(f"s.{c}" for c in cols)
            + " FROM slide_summary s JOIN facility f ON f.id = s.facility_id "
            "WHERE f.name = ? AND s.model = ?",
            (target, slide_summary.model_name()),
        ).fetchall()
    except Exception:
        return {}
    out = {}
    for r in rows:
        g = (lambda k, i: r[k] if not isinstance(r, tuple) else r[i])
        rec = {key: g(col, i + 1) or ""
               for i, (col, key) in enumerate(_SUMMARY_TEXT_COLS)}
        off = 1 + len(_SUMMARY_TEXT_COLS)
        for i, (col, key, kind) in enumerate(_SUMMARY_JSON_COLS):
            try:
                val = _json.loads(g(col, off + i) or "null")
            except Exception:
                val = None
            rec[key] = val if isinstance(val, kind) else kind()
        # 形ごとの中身（points / cards など）は上の階層に展開する。
        # 描画側は b["slide_summaries"][slide]["points"] のように読む。
        for k, v in (rec.pop("data", None) or {}).items():
            rec.setdefault(k, v)
        out[g("slide", 0)] = rec
    return out


def _topic_shifts(conn, facility_id, change_points) -> dict:
    """{'YYYY-MM': 言及率の動き}。失敗しても分析全体は落とさない。"""
    if not facility_id or not change_points:
        return {}
    try:
        from . import monthly_topics  # noqa: PLC0415

        got = monthly_topics.shifts_for_change_points(
            conn, facility_id, change_points)
    except Exception:
        return {}
    return {ym: ms.as_facts() for ym, ms in got.items()}


def _attach_translations(conn, facility_id, vs):
    """代表口コミに、保存済みの和訳（text_ja）を raw_ja として添える。

    引用は原文が正なので raw は変えない。日本語以外の抜粋の下に
    訳を併記するために使う（2026-11-30）。訳が無ければ何もしない。
    """
    if not vs or not facility_id:
        return vs
    for v in vs:
        raw = (getattr(v, "raw", "") or "").strip()
        if not raw or getattr(v, "raw_ja", None):
            continue
        try:
            row = conn.execute(
                "SELECT text_ja FROM review WHERE facility_id = ? AND text = ? "
                "AND text_ja IS NOT NULL LIMIT 1", (facility_id, raw)).fetchone()
        except Exception:
            row = None
        if row and row[0]:
            try:
                v.raw_ja = row[0]
            except Exception:
                pass
    return vs


def _facility_counts(conn, names: list) -> list:
    """[(施設名, 口コミ件数), ...]。並びは渡した順（対象施設が先頭）。"""
    out = []
    for n in names:
        try:
            row = conn.execute(
                "SELECT COUNT(*) FROM review r JOIN facility f ON f.id = r.facility_id "
                "WHERE f.name = ?", (n,)).fetchone()
            out.append((n.replace("　", " "), int(row[0] if row else 0)))
        except Exception:
            continue
    return out


def _data_range(conn, names: list) -> str:
    """「2023/11/20 ～ 2026/11/19」。分からなければ空文字。"""
    if not names:
        return ""
    ph = ",".join("?" * len(names))
    try:
        row = conn.execute(
            f"SELECT MIN(r.review_date), MAX(r.review_date) FROM review r "
            f"JOIN facility f ON f.id = r.facility_id "
            f"WHERE f.name IN ({ph}) AND r.review_date IS NOT NULL AND r.review_date != ''",
            names).fetchone()
    except Exception:
        return ""
    if not row or not row[0] or not row[1]:
        return ""
    fmt = lambda d: str(d)[:10].replace("-", "/")
    return f"{fmt(row[0])} ～ {fmt(row[1])}"


def _review_evidence(conn, target: str):
    """review_evidence.Evidence。失敗しても分析全体は落とさない。"""
    try:
        from . import review_evidence  # noqa: PLC0415

        return review_evidence.build(conn, target)
    except Exception:
        return None


def _nmsi_cached(conn, target: str) -> dict | None:
    """保存済みの NMSI。無ければ None（計算はしない）。

    src.nmsi は openai を要求しうるので、遅延 import して失敗しても
    スライド全体を落とさない（NMSI はレポートの付加情報であって主役ではない）。
    """
    try:
        from .nmsi import run as nmsi_run  # noqa: PLC0415

        return nmsi_run.get_result(conn, target)
    except Exception:
        return None


def build_bundle(
    conn: sqlite3.Connection,
    target: str,
    topic_results: dict,      # {facility_name: topic_score.TopicScoreResult}
    profile,                  # text_analysis.TextProfile
    insights,                 # llm.InsightResult | None
    peers_override: list | None = None,  # 指定競合モード: 明示的な比較施設リスト
    change_points: list | None = None,   # LLMで説明文を入れた変化点（SLIDE 4）
    voices_result: list | None = None,   # LLMが選んだ代表口コミ（SLIDE 6）
    discussion_result=None,              # SLIDE 7: LLMの出力 dict、または
                                         # 課題リストを受け取って dict を返す callable
) -> dict:
    frow = conn.execute(
        "SELECT id, category, general_rating, floor_area FROM facility WHERE name = ?", (target,)
    ).fetchone()
    fid = frow["id"] if frow else None
    category = (frow["category"] if frow and frow["category"] else "—")
    general_rating = frow["general_rating"] if frow else None
    floor_area = frow["floor_area"] if frow else None

    n_reviews = conn.execute(
        "SELECT COUNT(*) FROM review WHERE facility_id = ?", (fid,)
    ).fetchone()[0] if fid else 0

    avg_row = conn.execute(
        "SELECT AVG(rating) FROM review WHERE facility_id = ? AND rating IS NOT NULL", (fid,)
    ).fetchone() if fid else None
    avg_rating = avg_row[0] if avg_row and avg_row[0] is not None else general_rating

    pr = conn.execute(
        "SELECT SUM(CASE WHEN rating >= 4 THEN 1 ELSE 0 END), COUNT(rating) "
        "FROM review WHERE facility_id = ? AND rating IS NOT NULL", (fid,)
    ).fetchone() if fid else None
    pos_rate = round(100 * pr[0] / pr[1]) if pr and pr[1] else None

    # ── 感情・トピックモデルによる比較（SLIDE 01-03 の素） ──────────── #
    # スコアの較正。基準は**母集団全体**（比較モードで絞る前の topic_results）に
    # すること。指定競合で選んだ5施設を基準にすると、同じ施設のスコアが
    # 「誰と比べたか」で変わってしまう。
    score_calibrated = False
    if config.SCORE_CALIBRATION:
        topic_results, score_calibrated = topic_score.calibrate_matrix(topic_results)

    ts = topic_results.get(target)
    valid_all = {n: r for n, r in topic_results.items() if r is not None and not r.empty}

    # ── 比較母数 ─────────────────────────────────────────────────── #
    # 指定競合モード（peers_override あり）では母数を「自施設＋選択した競合」に
    # 絞る。以降の順位・スコア分布・各観点の基準値がすべてこの範囲で計算される。
    # マーケットモードでは従来どおり DB 全施設が母数。
    is_competitor_mode = peers_override is not None
    if is_competitor_mode:
        peers = [p for p in peers_override if p != target]
        valid = {n: r for n, r in valid_all.items() if n == target or n in peers}
    else:
        peers = analysis.facilities_by_type(conn, "comparison")
        valid = valid_all
    peer_valid = [p for p in peers if p in valid_all and p != target]
    scope_label = "選択競合内" if is_competitor_mode else "市場内"
    scope_noun = "選択競合" if is_competitor_mode else "市場"

    multi = len(valid) >= 2 and target in valid

    order = topic_score.TOPIC_ORDER
    target_scores = ts.sentiment_by_topic() if (ts and not ts.empty) else {}

    # 各観点の基準値。指定競合モードは「選択競合の平均」（自施設は母数が小さく
    # 自分自身に引きずられるため除外）。マーケットモードは母数全体の平均。
    baseline_src = {n: valid_all[n] for n in peer_valid} if is_competitor_mode else valid
    overall_topic = {}
    for t in order:
        vals = [r.sentiment_by_topic().get(t) for r in baseline_src.values()]
        vals = [v for v in vals if v is not None]
        overall_topic[t] = (sum(vals) / len(vals)) if vals else 50.0
    has_baseline = bool(baseline_src) and multi
    baseline_label = (
        # 「競合平均」に統一（2026-11-30）。資料内で「選択競合の平均」
        # 「比較基準」「競合平均」が混ざり、同じものか読み手が迷った。
        ("競合平均" if is_competitor_mode else "全体平均")
        if has_baseline else "中立(50)"
    )

    diffs = []
    for t in order:
        tv = target_scores.get(t)
        if tv is None:
            continue
        base = overall_topic[t] if has_baseline else 50.0
        diffs.append((t, round(tv, 2), round(base, 2), round(tv - base, 2)))
    diffs_sorted = sorted(diffs, key=lambda x: x[3], reverse=True)
    strengths = diffs_sorted[:5]
    weaknesses = list(reversed(diffs_sorted[-5:])) if len(diffs_sorted) >= 1 else []

    # 観点ごとの「言及量」。ホバーの根拠カードで
    #   「その数字、何件の口コミから言ってるの？」に答えるために持たせる。
    # salience は平均トピック確率（Σ=1）なので、1/22 = 4.5% が「何も言及が
    # 無いときの水準」。これを下回る観点は実質「測れていない」。
    #   （較正はそういう観点にも施設全体の平均感情を配ってしまうので、
    #     未測定の軸が強み/弱みとして描かれる。数値の脇に言及量を出して
    #     読み手が割り引けるようにする。静的な表示でも白抜きにする。）
    topic_salience: dict[str, float] = {}
    if ts and not ts.empty:
        topic_salience = {t.name: t.salience_pct for t in ts.topics}
    salience_floor = round(100.0 / len(topic_salience), 1) if topic_salience else 0.0

    overall_score = ts.weighted_sentiment_100 if (ts and not ts.empty) else None

    # 全体順位・全体平均との差（トピック総合スコアで）
    fac_overall = {n: r.weighted_sentiment_100 for n, r in valid.items()}
    ranked = sorted(fac_overall.items(), key=lambda z: -z[1])
    total_fac = len(ranked)
    rank = next((i + 1 for i, (nm, _) in enumerate(ranked) if nm == target), None)
    overall_mean = (sum(fac_overall.values()) / len(fac_overall)) if fac_overall else None
    d_overall = (overall_score - overall_mean) if (multi and overall_score is not None) else None

    peer_mean = (sum(fac_overall[p] for p in peer_valid) / len(peer_valid)) if peer_valid else None
    d_peer = (overall_score - peer_mean) if (peer_mean is not None and overall_score is not None) else None

    # ── 比較対象施設カード（同カテゴリ優先で最大5件・写真つき）────────── #
    PEER_DISPLAY_CAP = 5
    peer_info: dict[str, dict] = {}
    if peer_valid:
        ph = ",".join("?" * len(peer_valid))
        for r in conn.execute(
            f"SELECT id, name, category FROM facility WHERE name IN ({ph})", peer_valid
        ).fetchall():
            peer_info[r["name"]] = {"id": r["id"], "category": r["category"]}
    same_cat = [p for p in sorted(peer_valid) if category != "—" and peer_info.get(p, {}).get("category") == category]
    other_cat = [p for p in sorted(peer_valid) if p not in same_cat]
    peer_display_names = (same_cat + other_cat)[:PEER_DISPLAY_CAP]

    peer_display = []
    for name in peer_display_names:
        pid = peer_info.get(name, {}).get("id")
        photo_uri = None
        if pid:
            p = db.get_photo(conn, pid)
            if p:
                photo_uri = f"data:{p['mime']};base64," + base64.b64encode(p["image"]).decode()
        peer_display.append({"name": name, "photo_data_uri": photo_uri})

    # ── 口コミ数の推移（月次・累積）─────────────────────────────────── #
    review_trend = []
    if fid:
        cum = 0
        for ym, cnt in db.monthly_review_counts(conn, fid):
            cum += cnt
            review_trend.append((ym, cum))

    # SLIDE 7「ディスカッションポイント」— 課題の抽出と優先度づけ。
    # 文章は LLM が書くが、課題そのもの・スコア・差・優先度はここで決める。
    _issues: list = []
    _actions: list = []

    def _topic_diff_label(entry):
        return f"{entry[0]}（{entry[3]:+.1f}pt）" if entry else "—"

    analysis_rows = [
        ("分析対象", target),
        ("比較母数", f"{scope_noun} {total_fac} 施設"),
        ("ピア施設数", f"{len(peer_valid)} 施設"),
        ("全体スコア", f"{overall_score}" if overall_score is not None else "—"),
        (f"{scope_label}順位", f"{rank} / {total_fac}" if rank else "—"),
        (f"{scope_noun}平均との差", f"{d_overall:+.2f}" if d_overall is not None else "—"),
        ("ピア平均との差", f"{d_peer:+.2f}" if d_peer is not None else "—"),
        ("最も強い差分", _topic_diff_label(strengths[0] if strengths else None)),
        ("最も弱い差分", _topic_diff_label(weaknesses[0] if weaknesses else None)),
    ]

    # インサイト（LLM があれば採用、なければ実データからテンプレ生成）
    if insights is not None and getattr(insights, "summary", None):
        insight = {
            "結論": insights.summary,
            "強み": "、".join(insights.strengths[:3]) if insights.strengths else (strengths[0][0] if strengths else "—"),
            "弱み": "、".join(insights.weaknesses[:3]) if insights.weaknesses else (weaknesses[0][0] if weaknesses else "—"),
            "示唆": "、".join(insights.implications[:2]) if insights.implications else "—",
        }
    elif strengths and weaknesses:
        s0, s1 = strengths[0], (strengths[1] if len(strengths) > 1 else strengths[0])
        w0, w1 = weaknesses[0], (weaknesses[1] if len(weaknesses) > 1 else weaknesses[0])
        insight = {
            "結論": (f"「{target}」は「{s0[0]}」「{s1[0]}」が{baseline_label}比で相対的に強い一方、"
                    f"「{w0[0]}」「{w1[0]}」が弱い。総合スコア {overall_score}"
                    f"（{scope_label} {total_fac}施設中 {rank}位）。"),
            "強み": f"「{s0[0]}」が {baseline_label}比 {s0[3]:+.1f}pt で最も高評価。「{s1[0]}」（{s1[3]:+.1f}pt）も強み。",
            "弱み": f"「{w0[0]}」が {w0[3]:+.1f}pt と最も低く改善余地。「{w1[0]}」（{w1[3]:+.1f}pt）も下位。",
            "示唆": f"「{w0[0]}」「{w1[0]}」の口コミ体験を底上げすることで、総合評価の向上が期待できます。",
        }
    else:
        insight = {"結論": f"「{target}」の口コミを分析しました。", "強み": "—", "弱み": "—", "示唆": "—"}

    # SLIDE 04（TF-IDF）: 特徴語 ＋ 象徴的な N=1 コメント
    samples = []
    if profile is not None and not profile.empty:
        samples = list(profile.high_rated[:2]) + list(profile.low_rated[:1])
    samples = [s for s in samples if s][:3]
    if not samples and fid:
        rows = conn.execute(
            "SELECT text FROM review WHERE facility_id = ? AND text IS NOT NULL AND text != '' "
            "ORDER BY LENGTH(text) DESC LIMIT 3", (fid,)
        ).fetchall()
        samples = [r[0] for r in rows]

    tfidf_words = []
    ranked_reviews = []
    if profile is not None and not profile.empty and not profile.tfidf_keywords.empty:
        tfidf_words = [str(w) for w in profile.tfidf_keywords["単語"].head(12).tolist()]
        if fid:
            _rows = conn.execute(
                "SELECT rating, text FROM review WHERE facility_id = ? "
                "AND text IS NOT NULL AND text != ''", (fid,)
            ).fetchall()
            ranked_reviews = text_analysis.symbolic_ranking(
                [(r[0], r[1]) for r in _rows], profile.tfidf_keywords, top_k=5
            )

    # SLIDE 02 — 22観点の並び順＋各スコア
    topic_names = [t for t in order if t in target_scores]
    topic_values = [round(target_scores[t], 1) for t in topic_names]

    # 比較施設ごとのトピックスコア（{施設名: {トピック: score}}）
    peer_topic_scores: dict[str, dict[str, float]] = {}
    for p in peer_valid:
        if p in valid:
            peer_topic_scores[p] = {t: round(v, 1) for t, v in valid[p].sentiment_by_topic().items()}

    # 全施設の総合スコア分布（ヒストグラム用）
    ranking_dist = sorted(fac_overall.values())

    # 上位何%か（SLIDE 2 の「上位19%」）
    percentile = round(100 * rank / total_fac) if (rank and total_fac) else None

    # 総合体験評価マッピング用（横軸=体験満足度／縦軸=推奨意向／バブル=再訪意向）。
    # 比較母数の全施設ぶんを返す（SLIDE 2 は市場全体、SLIDE 3 は競合のみを描く）。
    outcome_map: dict[str, dict[str, float]] = {}
    for _nm, _r in valid.items():
        _sb = _r.sentiment_by_topic()
        outcome_map[_nm] = {
            t: round(_sb.get(t, 50.0), 1) for t in topic_score.OUTCOME_TOPICS
        }

    # マーケット傾向（この市場で評価されやすい／課題になりやすい指標）。
    # driver 指標の母数平均を高い順・低い順に並べる。
    _mkt = [(t, overall_topic[t]) for t in topic_score.DRIVER_TOPICS if t in overall_topic]
    _mkt.sort(key=lambda x: -x[1])
    market_trend_good = [t for t, _ in _mkt[:5]]
    market_trend_bad = [t for t, _ in _mkt[-5:]][::-1]

    # 月別ポジ/ネガ件数
    monthly_pos_neg = db.monthly_rating_counts(conn, fid) if fid else []

    # SLIDE 4「時間軸分析」— 月次のポジ/ネガ要因スコアと、評価が動いた月。
    # 変化点の説明文は LLM が後から埋める（analysis_mode 側）。ここでは
    # 検出と影響ptの算出だけを決定論的に行う。
    monthly_series = db.monthly_sentiment_series(conn, fid) if fid else []
    if change_points is None:
        change_points = timeline.detect_change_points(monthly_series)

    # SLIDE 6「特徴的な口コミ」— LLM が選んでいなければキーワードで決定論的に選ぶ
    if voices_result is None:
        _vrows = conn.execute(
            "SELECT rating, text FROM review WHERE facility_id = ? "
            "AND text IS NOT NULL AND text != ''", (fid,)
        ).fetchall() if fid else []
        voices_result = voices.pick_fallback([(r[0], r[1]) for r in _vrows])

    # ── 分析期間 ────────────────────────────────────────────────────── #
    # 固定値ではなく、その施設の口コミが実際にカバーしている範囲から出す。
    # スライドによって対象が違うので2種類返す:
    #   period_label       … 対象施設だけ（SLIDE 1「施設・基本情報」など）
    #   period_label_scope … 対象施設＋比較施設（比較系スライドのヘッダ）
    def _ym(s: str) -> str:
        return f"{s[:4]}/{s[5:7].lstrip('0')}" if len(s) >= 7 else str(s)

    def _period_of(names: list[str]) -> str:
        if not names:
            return ""
        ph = ",".join("?" * len(names))
        row = conn.execute(
            f"SELECT MIN(r.review_date), MAX(r.review_date) FROM review r "
            f"JOIN facility f ON f.id = r.facility_id "
            f"WHERE f.name IN ({ph}) AND r.review_date IS NOT NULL AND r.review_date != ''",
            names,
        ).fetchone()
        if not row or not row[0] or not row[1]:
            return ""
        return f"{_ym(row[0])}〜{_ym(row[1])}"

    period_label = _period_of([target])
    period_label_scope = _period_of([target] + peer_valid) or period_label

    _bundle_for_issues = {
        "topic_names": topic_names, "topic_values": topic_values,
        "overall_topic": overall_topic, "baseline_label": baseline_label,
    }
    _issues = discussion.pick_issues(_bundle_for_issues)
    # callable を渡せる。課題はここで確定するので、LLM 呼び出しのためだけに
    # build_bundle を2回走らせずに済む。
    if callable(discussion_result) and _issues:
        discussion_result = discussion_result(_issues)
    if discussion_result is not None and _issues:
        _actions = discussion.apply_llm_result(_issues, discussion_result) or []
    if not _actions and _issues:
        _actions = discussion.fallback_actions(_issues)

    return {
        "target": target,
        "category": category,
        "n_reviews": n_reviews,
        "avg_rating": round(float(avg_rating), 1) if avg_rating is not None else None,
        "pos_rate": pos_rate,
        "rank": rank,
        "total_fac": total_fac,
        # 比較母数のスコープ（指定競合モードか市場全体か）— スライドの見出しに使う
        "comparison_scope": "competitor" if is_competitor_mode else "market",
        "score_calibrated": score_calibrated,
        "scope_label": scope_label,   # 「選択競合内」/「市場内」
        "scope_noun": scope_noun,     # 「選択競合」/「市場」
        "period_label": period_label,              # 対象施設の口コミ期間
        "period_label_scope": period_label_scope,  # 対象施設＋比較施設の口コミ期間
        "date": f"{date.today():%Y年%m月%d日}",
        "basis": baseline_label,
        "baseline_label": baseline_label,
        "strengths": strengths,
        "weaknesses": weaknesses,
        "analysis_rows": analysis_rows,
        "insight": insight,
        "samples": samples,
        "tfidf_words": tfidf_words,
        "ranked_reviews": ranked_reviews,
        "n1_note": insight["示唆"],
        "topic_names": topic_names,
        "topic_values": topic_values,
        # カテゴリ別のスコアと順位（7カテゴリ）。軸を入れ替えても
        # src/categories.py の CATEGORIES を直せば集計側は変わらない。
        # 順位の母数は比較の範囲（指定競合なら自施設＋選んだ施設）。以前は
        # valid_all（DB全施設）で、新しい資料に唯一「市場内の順位」が残っていた。
        "category_scores": _category_scores(target, valid),
        "overall_sentiment": overall_score,
        "n_sentences": ts.n_sentences if (ts and not ts.empty) else 0,
        # APPENDIX — 比較対象（ピア）施設の一覧
        "peer_names": sorted(peer_valid),
        "peer_count": len(peer_valid),
        # SLIDE 2-5 追加データ
        "ranking_dist": ranking_dist,
        "percentile": percentile,
        "outcome_map": outcome_map,
        "market_trend_good": market_trend_good,
        "market_trend_bad": market_trend_bad,
        # この分析が何件に支えられているか。「4.50」と「4.70」を同じ見た目で
        # 並べる以上、分母と誤差を一緒に出さないと順位が独り歩きする。
        "reliability": _reliability(conn, target),
        # 各ページの要約も**保存済みを読むだけ**。生成は管理モードで事前に行う。
        #   スライドは描画のたびに走るので、ここから LLM を呼ぶと歯止めが無い。
        "slide_summaries": _slide_summaries(conn, target),
        # NMSI は**保存済みがあれば載せるだけ**。ここで計算しない。
        #   スライドは描画のたびに走るので、ここから LLM を呼ぶと歯止めが無い。
        #   計算は管理モード（ログイン必須）だけで行う。
        "nmsi": _nmsi_cached(conn, target),
        "overall_topic": overall_topic,
        "topic_salience": topic_salience,
        "salience_floor": salience_floor,
        "peer_topic_scores": peer_topic_scores,
        "monthly_pos_neg": monthly_pos_neg,
        "monthly_series": monthly_series,
        "change_points": change_points,
        # 変化点が無いとき（期間が短い・件数が少ない）に代わりに出す参考の月
        "month_highlights": ([] if change_points
                             else timeline.month_highlights(monthly_series)),
        # SLIDE 4 — 変化点の月に言及率が動いた話題。**要約の材料専用**で、
        #   画面には出さない。これが無いと、要因に触れた途端に口コミに
        #   無い場面が書かれる（2026-11-29 までは手作業で集計していた）。
        "topic_shifts": _topic_shifts(conn, fid, change_points),
        # 口コミから測れる事実（言及率・平均★・原文の抜粋）。**要約の材料
        #   専用**で画面には出さない。指標スコアだけでは具体を書けないため
        #   （2026-11-29。8枚目の未来像が指標名の言い換えになっていた）。
        "review_evidence": _review_evidence(conn, target),
        # APPENDIX（20261127版）。対象→比較施設の順の件数と、収集期間（日単位）。
        "facility_counts": _facility_counts(conn, [target] + list(peer_valid)),
        "data_range": _data_range(conn, [target] + list(peer_valid)),
        "voices": _attach_translations(conn, fid, voices_result),
        "issues": _issues,
        "actions": _actions,
        # SLIDE 1（施設・基本情報）— 比較対象カード（同カテゴリ優先・写真つき最大5件）
        "peer_display": peer_display,
        "peer_display_same_category": bool(same_cat),
        # SLIDE 1 — 口コミ数の推移（月次・累積）: [(YYYY-MM, 累積件数), ...]
        "review_trend": review_trend,
        # PROFILE（プレビューで写真アップ / 住所自動取得 / 手入力を上書き）
        "address": None,
        "access": None,
        "open_year": None,
        "floor_area": floor_area,
        "photo_data_uri": None,
    }


# ═══════════════════════════════════════════════════════════════════════════
# 旧スライド描画（html_overview / html_slide01 / html_market_position ほか）は
# 2026-08 の刷新で src/slides.py に置き換えたため削除した。デザインの正は
# docs/design/slide_p03..p12.png（20260726_VoiceBAUM_v1.pdf）で、描画は
# slides.slide0_disclaimer / slide1_facility_info / … / slide7_discussion。
# このモジュールは build_bundle（スライドに渡すデータの組み立て）に専念する。
# ═══════════════════════════════════════════════════════════════════════════
