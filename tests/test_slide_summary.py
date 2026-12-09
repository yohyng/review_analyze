"""スライドごとの「このページが示していること」（LLM生成）。

設計の要:
  - スライドは描画のたびに走る。**描画から課金が飛ばないこと**。
  - 生成は事前に1回。鍵は (施設, スライド, 事実のハッシュ, モデル)。
    元の数字が変われば作り直され、文言だけ変えても作り直されない。
  - テストから本物のAPIを叩かないこと（課金される）。
"""
from __future__ import annotations

import json

import pytest

from src import db, slide_summary as ss


def _bundle(**over):
    b = {
        "target": "デモ美術館", "n_reviews": 500,
        "baseline_label": "全体平均", "scope_label": "市場内",
        "rank": 3, "total_fac": 46, "overall_sentiment": 74.0,
        "topic_names": ["展示", "価格", "接客"],
        "topic_values": [80.0, 40.0, 65.0],
        "overall_topic": {"展示": 60.0, "価格": 55.0, "接客": 60.0},
        "peer_names": ["競合A", "競合B"],
        "peer_topic_scores": {
            "競合A": {"展示": 60.0, "価格": 70.0, "接客": 50.0},
            "競合B": {"展示": 90.0, "価格": 30.0, "接客": 65.0},
        },
    }
    b.update(over)
    return b


def _conn(tmp_path, facility="デモ美術館"):
    conn = db.get_conn(tmp_path / "s.db")
    db.init_db(conn)
    db.upsert_facility(conn, facility, ftype="target")
    return conn


def _fake_llm(monkeypatch, headline="順位は上位", body="46施設中3位。",
              err="", counter=None):
    from src import llm

    def _call(prompt, api_key, **kw):
        if counter is not None:
            counter.append(prompt)
        if err:
            return None, err
        # カテゴリ別要約は {カテゴリ: 1文} で返る。
        if '"categories"' in prompt:
            from src import categories as _c
            return {"overall": "総合評価の本文。",
                    "categories": {k: f"{k}の要約。" for k in _c.ORDER}}, ""
        # コンテンツ／空間設計の2列3行（10P）。
        if '"matrix"' in prompt:
            return {"matrix": {c: {r: f"{c}の{r}。" for r in ss.MATRIX_ROWS}
                               for c in ss.MATRIX_COLUMNS}}, ""
        # 時間軸（20261127版）
        if '"points"' in prompt:
            return {"headline": "期間全体の傾向。", "points": []}, ""
        # 口コミカード
        if '"cards"' in prompt:
            return {"cards": [{"title": "見出し", "summary": "要約。",
                               "excerpt": "", "implication": "示唆する。"}] * 4}, ""
        # ディスカッション
        if '"strengthen"' in prompt:
            c = {"title": "方向\n二行目", "seen": "見えた。", "proposal": "施策。",
                 "question": "問い？", "icon": "planet"}
            return {"strengthen": [c] * 3, "improve": [c] * 3, "band": c}, ""
        # 未来像 A・B・C（8枚目）。
        if '"plans"' in prompt:
            return {"overall": "全体まとめ。",
                    "plans": [{"name": f"方向性{t}", "seen": "見えた可能性",
                               "change": "どう変えるか", "question": "議論すること。"}
                              for t in "ABC"],
                    "foundation": [{"title": "基盤", "detail": "中身"}]}, ""
        # 競合1施設ごとの差分（7P）。
        if '"competitors"' in prompt:
            return {"competitors": [
                {"name": n, "headline": f"{n}との違い", "diff": "差分",
                 "reading": "読み解き", "hypothesis": "仮説"}
                for n in ("競合A", "競合B")]}, ""
        # 箇条書き型のページは形が違う。プロンプトの出力指示で見分ける。
        if '"bullets"' in prompt:
            return {"bullets": ["**見立て1。**「情報提供」で上回る。",
                                "**見立て2。**「空間の質感」で下回る。",
                                "**見立て3。**「再訪意向」が低い。"]}, ""
        return {"headline": headline, "body": body}, ""

    monkeypatch.setattr(llm, "call_json", _call)


# ── 何を渡すか ───────────────────────────────────────────────────── #
def test_facts_carry_numbers_not_html():
    """HTMLを投げない。体裁の話をされるし、トークンも無駄になる。"""
    f = ss.facts_for("slide2_market_position", _bundle())
    blob = json.dumps(f, ensure_ascii=False)
    assert "<div" not in blob and "cqw" not in blob
    assert f["順位"] == 3 and f["母数"] == 46
    assert f["総合スコア5点"] == pytest.approx(3.7)


def test_facts_differ_per_slide():
    b = _bundle(nmsi={"nmsi": 72.4, "interpretation": "高満足", "phases": []},
                reliability={"total": 500, "usable": 400, "foreign": 60,
                             "rating_mean": 4.3, "rating_lo": 4.2,
                             "rating_hi": 4.4})
    a = ss.facts_for("slide8_nmsi", b)
    c = ss.facts_for("slide9_data_quality", b)
    assert a["NMSI"] == 72.4
    assert c["使えた"] == 400 and c["日本語以外"] == 60
    assert a != c


def test_every_listed_slide_produces_facts():
    b = _bundle()
    for slide in ss.SLIDE_TITLES:
        f = ss.facts_for(slide, b)
        assert f.get("施設") == "デモ美術館", slide


# ── 鍵の持ち方 ───────────────────────────────────────────────────── #
def test_hash_follows_the_numbers():
    b1 = _bundle()
    b2 = _bundle(rank=5)                     # 数字が変わった
    s = "slide2_market_detail"
    assert ss.fact_hash(ss.facts_for(s, b1)) != ss.fact_hash(ss.facts_for(s, b2))


def test_hash_is_stable_for_the_same_numbers():
    s = "slide2_market_detail"
    h1 = ss.fact_hash(ss.facts_for(s, _bundle()))
    h2 = ss.fact_hash(ss.facts_for(s, _bundle()))
    assert h1 == h2


# ── 保存と読み出し ───────────────────────────────────────────────── #
def test_get_does_not_talk_to_the_network(tmp_path, monkeypatch):
    """描画側が呼ぶ経路。ここから課金が飛んではいけない。"""
    from src import llm

    def _boom(*a, **k):
        raise AssertionError("描画から LLM を呼んでいる")

    monkeypatch.setattr(llm, "call_json", _boom)
    conn = _conn(tmp_path)
    assert ss.get(conn, "デモ美術館", "slide2_market_detail", _bundle()) is None


def test_round_trip(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    b = _bundle()
    _fake_llm(monkeypatch)

    s, err = ss.generate("slide2_market_detail", b, "KEY")
    assert not err and s.headline == "順位は上位"
    ss.save(conn, "デモ美術館", "slide2_market_detail", b, s)

    got = ss.get(conn, "デモ美術館", "slide2_market_detail", b)
    assert got and got.body == "46施設中3位。" and got.from_cache


def test_changing_the_numbers_invalidates_the_summary(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    _fake_llm(monkeypatch)
    b = _bundle()
    s, _ = ss.generate("slide2_market_detail", b, "KEY")
    ss.save(conn, "デモ美術館", "slide2_market_detail", b, s)

    moved = _bundle(rank=11)
    assert ss.get(conn, "デモ美術館", "slide2_market_detail", moved) is None, \
        "数字が変わったのに古い要約を返している"


def test_changing_the_model_invalidates_the_summary(tmp_path, monkeypatch):
    from src import llm

    conn = _conn(tmp_path)
    _fake_llm(monkeypatch)
    b = _bundle()
    ss.save(conn, "デモ美術館", "slide8_nmsi", b,
            ss.Summary("slide8_nmsi", "x", "y"))
    assert ss.get(conn, "デモ美術館", "slide8_nmsi", b)

    monkeypatch.setenv("GEMINI_MODEL", "別モデル")      # secrets/環境変数で切り替えたとき
    assert ss.get(conn, "デモ美術館", "slide8_nmsi", b) is None


# ── 一括生成 ─────────────────────────────────────────────────────── #
def test_build_all_skips_what_is_already_there(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    calls: list = []
    _fake_llm(monkeypatch, counter=calls)
    b = _bundle()

    class _V:
        quadrant, raw, quote, rating = "維持すべき価値", "展示がよかった。", "", 5
    b["voices"] = [_V()]
    first = ss.build_all(conn, "デモ美術館", b, "KEY")
    assert first["created"] == len(ss.DECK_SLIDES)
    assert len(calls) == len(ss.DECK_SLIDES)

    calls.clear()
    second = ss.build_all(conn, "デモ美術館", b, "KEY")
    assert second["cached"] == len(ss.DECK_SLIDES)
    assert second["created"] == 0
    assert calls == [], "保存済みなのに再度呼んでいる"

    calls.clear()
    ss.build_all(conn, "デモ美術館", b, "KEY", force=True)
    assert len(calls) == len(ss.DECK_SLIDES)


def test_build_all_reports_failures_without_stopping(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    _fake_llm(monkeypatch, err="API エラー (429)")
    r = ss.build_all(conn, "デモ美術館", _bundle(), "KEY",
                     slides=["slide8_nmsi", "slide9_data_quality"])
    assert r["created"] == 0 and len(r["failed"]) == 2
    assert "429" in r["failed"][0][1]


def test_generate_survives_a_junk_response(tmp_path, monkeypatch):
    from src import llm
    monkeypatch.setattr(llm, "call_json", lambda *a, **k: (["これは配列"], ""))
    s, err = ss.generate("slide8_nmsi", _bundle(), "KEY")
    assert not s and err


def test_prompt_forbids_making_things_up():
    """数字にない話をさせない。レポートに載る文なので。"""
    assert "数字にない話をしないこと" in ss.PROMPT
    assert "推測を書かないこと" in ss.PROMPT
    assert "JSON" in ss.PROMPT


# --------------------------------------------------------------------------- #
# 箇条書き型のページ（2026-11-15 のデッキ指示より）
#   「このエリアに、この表から言えることの要約を AI に生成してほしい」
# --------------------------------------------------------------------------- #
def test_slide3_uses_its_own_prompt():
    assert ss.is_bullet_slide("slide3_competitor_compare")
    assert not ss.is_bullet_slide("slide2_market_detail")
    p = ss.prompt_for("slide3_competitor_compare")
    assert p is not ss.PROMPT
    assert '"bullets"' in p


def test_slide3_prompt_keeps_the_department_rules():
    """利用部門が書いた条件を落とさないこと。言い換えもしない。"""
    p = ss.prompt_for("slide3_competitor_compare")
    for rule in ("点数や順位は本文に記載しない",
                 "「全体平均」列は施設数に含めない",
                 "因果関係を断定しない",
                 "表にない原因、口コミの内容、具体的な利用場面は補わない"):
        assert rule in p, rule


def test_bullets_are_generated_and_capped(tmp_path, monkeypatch):
    _fake_llm(monkeypatch)
    s, err = ss.generate("slide3_competitor_compare", _bundle(), "KEY")
    assert not err
    assert len(s.bullets) == 3
    assert not s.headline and not s.body     # 箇条書き型は見出しを使わない
    assert bool(s)


def test_empty_bullets_is_an_error_not_a_blank_page(tmp_path, monkeypatch):
    from src import llm
    monkeypatch.setattr(llm, "call_json", lambda *a, **k: ({"bullets": []}, ""))
    s, err = ss.generate("slide3_competitor_compare", _bundle(), "KEY")
    assert err and not s


def test_bullets_survive_save_and_load(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    _fake_llm(monkeypatch)
    b = _bundle()
    s, _ = ss.generate("slide3_competitor_compare", b, "KEY")
    ss.save(conn, "デモ美術館", "slide3_competitor_compare", b, s)
    got = ss.get(conn, "デモ美術館", "slide3_competitor_compare", b)
    assert got is not None
    assert got.bullets == s.bullets
    assert got.from_cache


# --------------------------------------------------------------------------- #
# カテゴリ別要約（2026-11-15 デッキ「評価軸のカテゴリごとの評価順位と要約」）
# --------------------------------------------------------------------------- #
def test_category_slide_uses_its_own_prompt():
    assert ss.is_category_slide("slide2_market_position")
    assert not ss.is_bullet_slide("slide2_market_position")
    p = ss.prompt_for("slide2_market_position")
    assert '"categories"' in p


def test_category_prompt_keeps_the_department_rules():
    p = ss.prompt_for("slide2_market_position")
    for rule in ("要約欄には数値を繰り返さない",
                 "低評価と判断せず",
                 "判断材料が限られる"):
        assert rule in p, rule


def test_category_summary_is_generated(tmp_path, monkeypatch):
    from src import categories as cat
    _fake_llm(monkeypatch)
    s, err = ss.generate("slide2_market_position", _bundle(), "KEY")
    assert not err
    assert set(s.categories) == set(cat.ORDER)
    assert s.overall == "総合評価の本文。"
    assert not s.bullets and not s.headline


def test_unknown_categories_are_dropped(monkeypatch):
    """資料の7カテゴリ以外を勝手に増やさない。"""
    from src import llm
    monkeypatch.setattr(llm, "call_json", lambda *a, **k: (
        {"categories": {"サービス": "ok", "知らない分類": "だめ"}}, ""))
    s, err = ss.generate("slide2_market_position", _bundle(), "KEY")
    assert not err
    assert set(s.categories) == {"サービス"}


def test_category_summary_survives_save_and_load(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    _fake_llm(monkeypatch)
    b = _bundle()
    s, _ = ss.generate("slide2_market_position", b, "KEY")
    ss.save(conn, "デモ美術館", "slide2_market_position", b, s)
    got = ss.get(conn, "デモ美術館", "slide2_market_position", b)
    assert got is not None and got.categories == s.categories


def test_slide2_asks_for_both_outputs_in_one_call():
    """全体評価とカテゴリ別は同じ材料を見る。LLM を2回呼ばない。"""
    p = ss.prompt_for("slide2_market_position")
    assert '"overall"' in p and '"categories"' in p


def test_overall_text_keeps_the_department_rules():
    """デッキ4P「全体評価」の指示。数値や順位を本文に書かせない。"""
    flat = " ".join(ss.prompt_for("slide2_market_position").split())
    for rule in ("順位、点数、平均との差は判断材料として使い、本文には記載しない",
                 "施設全体に広げて 表現しない".replace(" ", "")):
        assert rule in flat.replace(" ", ""), rule


def test_overall_survives_save_and_load(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    _fake_llm(monkeypatch)
    b = _bundle()
    s, _ = ss.generate("slide2_market_position", b, "KEY")
    ss.save(conn, "デモ美術館", "slide2_market_position", b, s)
    got = ss.get(conn, "デモ美術館", "slide2_market_position", b)
    assert got is not None and got.overall == s.overall


def test_missing_overall_is_not_an_error(monkeypatch):
    """LLM が overall を返さなくても、カテゴリ側は捨てない。"""
    from src import llm
    monkeypatch.setattr(llm, "call_json", lambda *a, **k: (
        {"categories": {"サービス": "ok"}}, ""))
    s, err = ss.generate("slide2_market_position", _bundle(), "KEY")
    assert not err
    assert s.overall == ""
    assert s.categories == {"サービス": "ok"}


# --------------------------------------------------------------------------- #
# 競合ごとの差分（2026-11-15 デッキ 7P「指定競合との比較」施設別の差分分析）
# --------------------------------------------------------------------------- #
def test_peer_slide_has_its_own_shape():
    assert ss.shape_of("slide3_competitor_detail") == "peers"
    assert ss.is_peer_slide("slide3_competitor_detail")
    assert not ss.is_bullet_slide("slide3_competitor_detail")
    assert not ss.is_category_slide("slide3_competitor_detail")


def test_shape_helpers_agree_with_the_table():
    """判定を2か所に持たない。ずれると要約が永久に表示されなくなる。"""
    for slide in ss.SLIDE_TITLES:
        shape = ss.shape_of(slide)
        assert ss.is_bullet_slide(slide) == (shape == "bullets")
        assert ss.is_category_slide(slide) == (shape == "categories")
        assert ss.is_peer_slide(slide) == (shape == "peers")
    # 形を宣言したページには、必ず専用プロンプトがあること
    assert set(ss.SHAPES) <= set(ss.PROMPTS)


def test_peer_facts_carry_the_difference_not_the_subtraction():
    """差はこちらで取る。LLM に引き算させない。"""
    f = ss.facts_for("slide3_competitor_detail", _bundle())
    rows = f["比較"]
    assert [r["競合施設"] for r in rows] == ["競合A", "競合B"]
    a = {x["指標"]: x for x in rows[0]["指標"]}
    # 展示 80.0 vs 60.0 → 5点換算で 4.0 vs 3.0、差 +1.0
    assert a["展示"]["対象"] == pytest.approx(4.0)
    assert a["展示"]["競合"] == pytest.approx(3.0)
    assert a["展示"]["差"] == pytest.approx(1.0)
    # 差の大きい順に並ぶ（符号ではなく絶対値）
    diffs = [abs(x["差"]) for x in rows[0]["指標"]]
    assert diffs == sorted(diffs, reverse=True)


def test_peer_facts_skip_axes_the_competitor_lacks():
    b = _bundle(peer_topic_scores={"競合A": {"展示": 60.0}, "競合B": {}})
    rows = ss.facts_for("slide3_competitor_detail", b)["比較"]
    assert [x["指標"] for x in rows[0]["指標"]] == ["展示"]
    assert rows[1]["指標"] == []          # 施設は落とさない。空で出す


def test_peer_summary_is_generated(monkeypatch):
    _fake_llm(monkeypatch)
    s, err = ss.generate("slide3_competitor_detail", _bundle(), "KEY")
    assert not err
    assert [p["name"] for p in s.peers] == ["競合A", "競合B"]
    assert s.peers[0]["hypothesis"] == "仮説"
    assert not s.bullets and not s.headline


def test_peer_order_follows_the_input_not_the_llm(monkeypatch):
    """左のマッピングと照合できなくなるので、返り順には従わない。"""
    from src import llm
    monkeypatch.setattr(llm, "call_json", lambda *a, **k: ({"competitors": [
        {"name": "競合B", "headline": "b", "diff": "d",
         "reading": "r", "hypothesis": "h"},
        {"name": "競合A", "headline": "a", "diff": "d",
         "reading": "r", "hypothesis": "h"},
    ]}, ""))
    s, err = ss.generate("slide3_competitor_detail", _bundle(), "KEY")
    assert not err
    assert [p["name"] for p in s.peers] == ["競合A", "競合B"]


def test_unknown_facilities_are_dropped(monkeypatch):
    """比較していない施設を勝手に増やさせない。"""
    from src import llm
    monkeypatch.setattr(llm, "call_json", lambda *a, **k: ({"competitors": [
        {"name": "競合A", "headline": "a", "diff": "d",
         "reading": "r", "hypothesis": "h"},
        {"name": "知らない館", "headline": "x", "diff": "d",
         "reading": "r", "hypothesis": "h"},
    ]}, ""))
    s, _ = ss.generate("slide3_competitor_detail", _bundle(), "KEY")
    assert [p["name"] for p in s.peers] == ["競合A"]


def test_peer_prompt_keeps_the_department_rules():
    flat = "".join(ss.prompt_for("slide3_competitor_detail").split())
    for rule in ("入力順にすべて取り上げて",
                 "点数や順位は論点を選ぶために使い",
                 "原因や利用者の心理を断定しない",
                 "具体的な場面や原文の内容を補わない"):
        assert rule in flat, rule


def test_peer_summary_survives_save_and_load(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    _fake_llm(monkeypatch)
    b = _bundle()
    s, _ = ss.generate("slide3_competitor_detail", b, "KEY")
    ss.save(conn, "デモ美術館", "slide3_competitor_detail", b, s)
    got = ss.get(conn, "デモ美術館", "slide3_competitor_detail", b)
    assert got is not None and got.peers == s.peers


# --------------------------------------------------------------------------- #
# コンテンツ／空間設計（2026-11-15 デッキ 10P下段「空間体験分析」の要約）
# --------------------------------------------------------------------------- #
def test_matrix_slide_has_its_own_shape():
    assert ss.shape_of("slide5_space_detail") == "matrix"
    assert ss.is_matrix_slide("slide5_space_detail")
    assert not ss.is_bullet_slide("slide5_space_detail")


def test_matrix_facts_split_the_axes_by_category():
    """並べ替えずに渡すと、コンテンツの話が空間設計の欄に書かれる。"""
    b = _bundle(topic_names=["品質", "雰囲気", "料金の適正さ"],
                topic_values=[80.0, 40.0, 60.0],
                overall_topic={"品質": 60.0, "雰囲気": 60.0})
    got = ss.facts_for("slide5_space_detail", b)["カテゴリ別の指標"]
    assert [x["指標"] for x in got["コンテンツ"]] == ["品質"]
    assert [x["指標"] for x in got["空間設計"]] == ["雰囲気"]
    # 料金はどちらのカテゴリでもないので載らない
    flat = [x["指標"] for v in got.values() for x in v]
    assert "料金の適正さ" not in flat
    assert got["コンテンツ"][0]["差"] == pytest.approx(1.0)


def test_matrix_summary_is_generated(monkeypatch):
    _fake_llm(monkeypatch)
    s, err = ss.generate("slide5_space_detail", _bundle(), "KEY")
    assert not err
    assert set(s.matrix) == set(ss.MATRIX_COLUMNS)
    assert set(s.matrix["コンテンツ"]) == set(ss.MATRIX_ROWS)
    assert not s.bullets and not s.headline


def test_matrix_unknown_rows_and_columns_are_dropped(monkeypatch):
    """資料の2列3行以外を増やさない。"""
    from src import llm
    monkeypatch.setattr(llm, "call_json", lambda *a, **k: ({"matrix": {
        "コンテンツ": {"強み": "ok", "知らない行": "だめ"},
        "知らない列": {"強み": "だめ"},
    }}, ""))
    s, err = ss.generate("slide5_space_detail", _bundle(), "KEY")
    assert not err
    assert set(s.matrix) == {"コンテンツ"}
    assert set(s.matrix["コンテンツ"]) == set(ss.MATRIX_ROWS)
    assert s.matrix["コンテンツ"]["強み"] == "ok"
    assert s.matrix["コンテンツ"]["評価の特徴"] == ""


def test_matrix_prompt_keeps_the_department_rules():
    flat = "".join(ss.prompt_for("slide5_space_detail").split())
    # 「具体的な展示名・場所・場面を補わない」は 2026-11-29 に
    # 「『口コミから測れること』に無い展示名・場所・場面を補わない」へ
    # 書き換えた。review_evidence が原文の抜粋を渡すようになったので、
    # 補ってはいけないのは「渡していないもの」に変わった。禁止の範囲は
    # 狭まっているが、**渡した範囲を超えないという縛りは残す。**
    for rule in ("点数や順位は論点の選定に使い",
                 "言及が少ないことを低評価と判断しない",
                 "に無い展示名・場所・場面を補わない",
                 "抜粋1件の内容を施設全体の傾向として広げない"):
        assert rule in flat, rule


def test_matrix_survives_save_and_load(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    _fake_llm(monkeypatch)
    b = _bundle()
    s, _ = ss.generate("slide5_space_detail", b, "KEY")
    ss.save(conn, "デモ美術館", "slide5_space_detail", b, s)
    got = ss.get(conn, "デモ美術館", "slide5_space_detail", b)
    assert got is not None and got.matrix == s.matrix


# ── 8枚目「施設の未来像 A・B・C」── #
def test_vision_plans_roundtrip(tmp_path, monkeypatch):
    """3案と基盤整備が保存され、同じ形で読み戻せること。"""
    conn = _conn(tmp_path)
    _fake_llm(monkeypatch)
    b = _bundle()

    s, err = ss.generate("slide8_vision", b, "KEY")
    assert not err
    assert [p["name"] for p in s.plans] == ["方向性A", "方向性B", "方向性C"]
    # アイコンが無ければ既定のものを入れる（描画で空にしない）
    assert s.foundation == [{"title": "基盤", "detail": "中身", "icon": "route"}]
    assert s.overall == "全体まとめ。"
    ss.save(conn, "デモ美術館", "slide8_vision", b, s)

    got = ss.get(conn, "デモ美術館", "slide8_vision", b)
    assert got and got.from_cache
    assert got.plans == s.plans and got.foundation == s.foundation
    assert got.overall == s.overall


def test_vision_never_returns_more_than_three_plans(monkeypatch):
    """資料は A・B・C の3列しかない。案を増やさせない。"""
    from src import llm

    monkeypatch.setattr(llm, "call_json", lambda *a, **k: (
        {"plans": [{"name": f"案{i}", "seen": "", "change": "", "question": ""}
                   for i in range(6)]}, ""))
    s, err = ss.generate("slide8_vision", _bundle(), "KEY")
    assert not err and len(s.plans) == ss.N_PLANS


def test_vision_without_plans_is_an_error(monkeypatch):
    """空の枠を出さないため、3案が無ければ失敗として扱う。"""
    from src import llm

    monkeypatch.setattr(llm, "call_json", lambda *a, **k: (
        {"overall": "まとめだけ", "plans": [{"seen": "名前が無い"}]}, ""))
    s, err = ss.generate("slide8_vision", _bundle(), "KEY")
    assert err and not s.plans


def test_vision_facts_do_not_leak_whole_reviews():
    """抜粋は切った原文だけ。長文をそのまま投げない。"""
    from src import review_evidence as rev

    ev = rev.Evidence(total=10, rating_mean=4.2, terms=[
        rev.TermFact(term="プラネタリウム", hits=5, total=10, rating_mean=4.0,
                     excerpts=[rev.clip("あ" * 500)])])
    facts = ss.facts_for("slide8_vision", _bundle(review_evidence=ev))
    rows = facts["口コミから測れること"]["話題"]
    assert len(rows) == 1
    assert len(rows[0]["抜粋"][0]) <= rev.EXCERPT_CHARS + 1   # 「…」のぶん


def test_vision_facts_omit_the_evidence_when_there_is_none():
    """空の配列を渡すと「話題が無かった」と読まれる。キー自体を出さない。"""
    facts = ss.facts_for("slide8_vision", _bundle())
    assert facts["口コミから測れること"] == {}


def test_deck_slides_all_have_a_shape_and_a_prompt():
    """既定で生成するページは、形と専用プロンプトが揃っていること。

    片方だけ登録すると、生成はできるのに描画側が読まない（または逆）という
    事故になる。実際に slide2_market_detail と slide2_market_position の
    取り違えでそれが起きている。
    """
    for slide in ss.DECK_SLIDES:
        assert slide in ss.SHAPES, slide
        assert slide in ss.PROMPTS, slide
        assert slide in ss.SLIDE_TITLES, slide


def test_deck_slides_do_not_pay_for_pages_nobody_shows():
    """生成文を読んでいないページを既定に入れない。

    slide6_voices は 2026-11-30 から生成する（口コミカードの見出し・示唆）。
    """
    assert "slide6_voices" in ss.DECK_SLIDES
    assert "slide9_data_quality" not in ss.DECK_SLIDES
    assert "slide2_market_detail" not in ss.DECK_SLIDES



def test_pages_without_material_are_skipped_not_charged(tmp_path, monkeypatch):
    """口コミが選ばれていなければ、口コミカードの文言は作らない。"""
    conn = _conn(tmp_path)
    calls: list = []
    _fake_llm(monkeypatch, counter=calls)
    res = ss.build_all(conn, "デモ美術館", _bundle(voices=[]), "KEY",
                       slides=["slide6_voices"])
    assert calls == [] and res["skipped"] == 1 and res["failed"] == []


def test_a_bare_list_is_wrapped_for_the_peer_page(monkeypatch):
    """JSON モードで外側の {"competitors": …} を省いて配列だけ返すことがある
    （2026-12-09「選択競合との比較 詳細：想定外の応答」）。名前の縮めも許す。"""
    from src import llm
    b = {"target": "T", "peer_names": ["魔法の文学館（江戸川区角野栄子児童文学館）", "B館"]}
    monkeypatch.setattr(llm, "call_json", lambda *a, **k: ([
        {"name": "B館", "headline": "h", "diff": "d", "reading": "r", "hypothesis": "x"},
        {"name": "魔法の文学館", "headline": "h2", "diff": "", "reading": "", "hypothesis": ""},
    ], ""))
    s, err = ss.generate("slide3_competitor_detail", b, "k")
    assert err == ""
    assert [p["name"] for p in s.peers] == ["魔法の文学館（江戸川区角野栄子児童文学館）", "B館"]


def test_peer_page_is_dropped_from_the_deck_without_a_summary(tmp_path):
    from src import slides
    b = _bundle()
    assert "slide3_competitor_detail" not in slides.deck_order(b)
    assert "slide3_competitor_detail" in slides.deck_order({**b, "deck_legacy": True})
