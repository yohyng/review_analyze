"""日本語以外の口コミ本文を和訳して、分析に乗せる。

■ なぜ必要か
  トピック判定は日本語キーワードとの TF-IDF 類似度、感情値は日本語の
  ポジ／ネガ語リストで出している。英語の本文はどちらにも当たらないので、
  **中立(50点)・トピックなし**として扱われる。しかも件数には入るので、
  施設のスコアを 50 へ引っ張る。実測（2026-11-30）:

      「スタッフの対応がひどく、とても不快だった。二度と行きたくない。」
        → 加重 28.9
      同じ内容の英語
        → 加重 50.0（中立）

  除外すれば分母から消えるが、それは「対象にしない」ということ。
  **訳して対象にする**のがここの方針。

■ やること
  1. 全件に language_of() を入れる（**通信しない。無料**）。
  2. 日本語以外の本文だけを LLM で和訳し、text_ja に保存する。

  判定済みの印は text_lang なので、2回目以降は未判定ぶんしか見ない。
  訳した本文は text_ja に残るので、**同じ口コミを2回訳すことはない**。

■ 残すもの
  原文（text）は書き換えない。引用は原文を正とし、言語構成の集計
  （reliability）も原文を見る。
"""
from __future__ import annotations

import re

from dataclasses import dataclass, field

# 1回のリクエストで訳す件数。多すぎると出力が途中で切れる。
# 1回の呼び出しで訳す件数。10 だと 1,900件で約190回になり、無料枠の
# 「1分あたり約10回」に当たって待たされた（2026-12-07 に約10分）。
BATCH = 40
# 同時に送る呼び出しの数。有料枠なら速くなり、無料枠なら上限に当たった分が
# 待ってやり直すだけ（_translate_with_retry）。
WORKERS = 4
# 上限（429）に当たったときのやり直し回数
RETRIES = 4
# 返答が崩れたときに半分に分けてやり直す回数の上限（40→20→10→5）。
# 上限なしだと1件まで分け続け、40件の塊1つで最大63回呼んで数分止まった
# （2026-12-21 本番「10 件を分けて訳し直しています」のまま進まない）。
MAX_SPLITS = 3
# 1回の呼び出しで待つ秒数
CALL_TIMEOUT = 60
# 分析の途中で和訳に使ってよい秒数。超えたら残りは後回しにして分析を進める
ANALYSIS_BUDGET_S = 120
TIMEUP = "__timeup__"

# 返答の形。指定すると崩れた JSON が返らなくなる（Gemini の responseSchema）
SCHEMA = {
    "type": "OBJECT",
    "properties": {"translations": {"type": "ARRAY", "items": {
        "type": "OBJECT",
        "properties": {"id": {"type": "INTEGER"}, "ja": {"type": "STRING"}},
        "required": ["id", "ja"]}}},
    "required": ["translations"],
}

# 訳す対象の言語。'symbols'（「👍」など）と 'empty' は訳す中身が無い。
TRANSLATABLE = ("foreign", "mixed")

# 1件あたりの上限。これより長い本文は切ってから渡す（訳も同じ長さに収まる）。
MAX_CHARS = 1200


@dataclass
class Result:
    scanned: int = 0        # language_of を入れた件数
    needed: int = 0         # 訳が必要と判定された件数
    translated: int = 0
    failed: int = 0
    deferred: int = 0       # 時間切れで今回は訳さなかった件数（次の分析で続きから）
    error: str = ""
    # 訳が入った施設。保存済みスコアは和訳前の本文で作られているので、
    # 呼び出し側が捨てる（precompute.invalidate_scores）。
    facility_ids: set = field(default_factory=set)

    def __bool__(self) -> bool:
        return not self.error


PROMPT = """次の口コミを日本語に訳してください。

- **訳すだけ。** 要約・補足・意見を加えないこと。
- 原文に無い情報を足さないこと。
- 固有名詞（施設名・展示名・地名）はそのまま、または一般的な日本語表記に
  するだけにとどめること。
- すでに日本語の部分はそのまま残すこと。
- 絵文字や記号はそのまま残すこと。
- 訳せない部分は原文のまま残すこと。

口コミ:
{items}

次のJSONだけを返してください。id は入力のものをそのまま使うこと。
{{"translations": [{{"id": 1, "ja": "..."}}]}}"""


# 和訳の費用の見込み（管理画面で押す前に出す）。
#   単価は gemini-2.5-flash の第三者サイト掲載値（2026-10 時点）で、公式表では未確認。
#   トークンは英語でおよそ4文字＝1。訳文（日本語＋JSONの形式）は原文の約1.6倍。
PRICE_IN_PER_M = 0.30        # USD / 100万トークン（入力）
PRICE_OUT_PER_M = 2.50       # USD / 100万トークン（出力）
JPY_PER_USD = 150
PROMPT_TOKENS_PER_CALL = 160


def pending_stats(conn, facility_name=None) -> tuple[int, int]:
    """訳待ちの件数と、本文の合計文字数（MAX_CHARS で頭打ち）。**本文は読まない。**

    管理画面の見込み表示のために pending() で本文ごと読んでいた。3万件あると
    開くたびに数MBを運ぶことになり、画面の切り替えが重かった（2026-12-11）。
    """
    ph = ",".join("?" * len(TRANSLATABLE))
    sql = (f"SELECT COUNT(*), COALESCE(SUM(MIN(LENGTH(r.text), {MAX_CHARS})), 0) "
           "FROM review r JOIN facility f ON f.id = r.facility_id "
           f"WHERE r.text_lang IN ({ph}) AND r.text_ja IS NULL "
           "AND r.text IS NOT NULL AND r.text != ''")
    args: list = list(TRANSLATABLE)
    names = _names_of(facility_name)
    if names:
        sql += f" AND f.name IN ({','.join('?' * len(names))})"
        args.extend(names)
    row = conn.execute(sql, tuple(args)).fetchone()
    return int(row[0] or 0), int(row[1] or 0)


def estimate_cost_from(n: int, chars: int, batch: int = BATCH) -> dict:
    """件数と合計文字数から見込みを出す（estimate_cost と同じ式）。"""
    calls = -(-n // batch) if n else 0
    tok_in = chars / 4 + calls * PROMPT_TOKENS_PER_CALL + n * 10
    tok_out = chars / 4 * 1.6 + n * 20
    usd = tok_in / 1e6 * PRICE_IN_PER_M + tok_out / 1e6 * PRICE_OUT_PER_M
    return {"n": n, "calls": calls, "tokens_in": int(tok_in),
            "tokens_out": int(tok_out), "jpy": usd * JPY_PER_USD}


def estimate_cost(rows: list, batch: int = BATCH) -> dict:
    """[(id, text), ...] から和訳の費用の見込み（円）を出す。"""
    chars = sum(len((t or "")[:MAX_CHARS]) for _, t in rows)
    calls = -(-len(rows) // batch) if rows else 0
    tok_in = chars / 4 + calls * PROMPT_TOKENS_PER_CALL + len(rows) * 10
    tok_out = chars / 4 * 1.6 + len(rows) * 20
    usd = tok_in / 1e6 * PRICE_IN_PER_M + tok_out / 1e6 * PRICE_OUT_PER_M
    return {"n": len(rows), "calls": calls, "tokens_in": int(tok_in),
            "tokens_out": int(tok_out), "jpy": usd * JPY_PER_USD}


# 判定結果をまとめて書く単位（IN 句に並べる id の数）。
MARK_CHUNK = 400


def _names_of(facility_name) -> list:
    return ([facility_name] if isinstance(facility_name, str)
            else list(facility_name or []))


def mark_languages(conn, facility_name=None, progress_cb=None) -> int:
    """language_of を未判定の行に入れる。**通信しない。**

    facility_name（1つかリスト）を渡すと、その施設の口コミだけを見る。

    2026-12-07 まで、ここは DB の全施設・全口コミを対象にし、1件ごとに
    UPDATE を1文ずつ送っていた。Turso は1文＝1往復なので、178施設ぶんの
    未判定が残っている本番では数十分かかり、分析が「言語判定・和訳」で
    止まって見えた（例外は出ないのでエラーにもならない）。
    いまは対象施設に絞り、同じ言語の行を MARK_CHUNK 件ずつ1文で書く。
    """
    from . import reliability  # noqa: PLC0415

    names = _names_of(facility_name)
    sql = "SELECT r.id, r.text FROM review r"
    args: tuple = ()
    if names:
        sql += (" JOIN facility f ON f.id = r.facility_id"
                f" WHERE r.text_lang IS NULL AND f.name IN ({','.join('?' * len(names))})")
        args = tuple(names)
    else:
        sql += " WHERE r.text_lang IS NULL"
    rows = conn.execute(sql, args).fetchall()
    by_lang: dict[str, list] = {}
    for r in rows:
        g = (lambda k, i: r[k] if not isinstance(r, tuple) else r[i])
        by_lang.setdefault(reliability.language_of(g("text", 1) or ""), []).append(g("id", 0))
    done = 0
    for lang, ids in by_lang.items():
        for i in range(0, len(ids), MARK_CHUNK):
            chunk = ids[i:i + MARK_CHUNK]
            conn.execute(
                f"UPDATE review SET text_lang = ? WHERE id IN ({','.join('?' * len(chunk))})",
                (lang, *chunk))
            done += len(chunk)
            if progress_cb:
                progress_cb(done, len(rows))
    if rows:
        conn.commit()
    return len(rows)


def pending(conn, facility_name=None) -> list:
    """訳が必要でまだ訳していない行を [(id, text), ...] で返す。

    facility_name は施設名1つか、施設名のリスト。比較施設も同じ条件で
    訳さないと、比較施設の英語の口コミだけ中立(50)のまま数えられ、
    比較の土俵が揃わない（2026-11-30）。
    """
    ph = ",".join("?" * len(TRANSLATABLE))
    sql = ("SELECT r.id, r.text FROM review r "
           "JOIN facility f ON f.id = r.facility_id "
           f"WHERE r.text_lang IN ({ph}) AND r.text_ja IS NULL "
           "AND r.text IS NOT NULL AND r.text != ''")
    args: list = list(TRANSLATABLE)
    names = _names_of(facility_name)
    if names:
        sql += f" AND f.name IN ({','.join('?' * len(names))})"
        args.extend(names)
    rows = conn.execute(sql, tuple(args)).fetchall()
    out = []
    for r in rows:
        g = (lambda k, i: r[k] if not isinstance(r, tuple) else r[i])
        out.append((g("id", 0), g("text", 1)))
    return out


def _translate_batch(rows: list, api_key: str) -> tuple[dict, str]:
    """[(id, text), ...] → ({id: 訳}, エラー)。"""
    from . import llm  # noqa: PLC0415

    import json  # noqa: PLC0415

    # 入力は正しい JSON で渡す（以前は Python の repr で、引用符の混ざった本文が
    # 崩れた形になっていた）
    items = "\n".join(json.dumps({"id": rid, "text": (text or "")[:MAX_CHARS]},
                                 ensure_ascii=False) for rid, text in rows)
    chars = sum(min(len(t or ""), MAX_CHARS) for _, t in rows)
    data, err = llm.call_json(PROMPT.format(items=items), api_key,
                              max_tokens=min(max(800, int(chars * 0.9) + 60 * len(rows)), 16000),
                              temperature=0.1, schema=SCHEMA,
                              timeout=CALL_TIMEOUT,
                              # 途中で切れたら枠を倍にせず、半分に分けて訳し直す
                              grow_on_max=False)
    if err or not isinstance(data, dict):
        return {}, (err or "想定外の応答")
    want = {rid for rid, _ in rows}
    out = {}
    for got in (data.get("translations") or []):
        if not isinstance(got, dict):
            continue
        try:
            rid = int(got.get("id", -1))
        except (TypeError, ValueError):
            continue
        ja = str(got.get("ja") or "").strip()
        # **知らない id は捨てる。** 別の口コミに訳を書き込ませない。
        if rid in want and ja:
            out[rid] = ja
    return out, ""


def run(conn, api_key: str, *, facility_name=None,
        batch: int = BATCH, progress_cb=None, mark_cb=None,
        limit: int | None = None, status_cb=None,
        budget_s: float | None = None) -> Result:
    """未判定に言語を入れ、日本語以外を訳して保存する。

    api_key が無ければ判定だけ行う（判定は無料なので、キーが無くても
    「何件が訳待ちか」は分かる）。
    """
    res = Result()
    try:
        res.scanned = mark_languages(conn, facility_name, progress_cb=mark_cb)
    except Exception as e:
        res.error = f"言語判定に失敗: {e}"
        return res

    rows = pending(conn, facility_name)
    res.needed = len(rows)
    if limit:
        rows = rows[:limit]     # 管理画面から少しずつ進める（途中で切られないように）
    if not rows or not api_key:
        return res

    import time  # noqa: PLC0415
    from concurrent.futures import ThreadPoolExecutor, as_completed  # noqa: PLC0415

    # 時間の上限。過ぎたら新しい呼び出しを始めず、残りは後回し（原文のまま）にする
    deadline = (time.monotonic() + budget_s) if budget_s else None

    chunks = [rows[i:i + batch] for i in range(0, len(rows), batch)]
    done = 0
    saved_ids: list = []
    if progress_cb:
        progress_cb(0, len(rows))
    # 通信だけを並べる。DB への書き込みはこのスレッドでまとめて行う
    # （Turso の接続をスレッド間で共有しない）。
    with ThreadPoolExecutor(max_workers=max(1, min(WORKERS, len(chunks)))) as ex:
        futs = {ex.submit(_translate_with_retry, c, api_key, status_cb,
                          deadline=deadline): c for c in chunks}
        for fut in as_completed(futs):
            chunk = futs[fut]
            try:
                got, err = fut.result()
            except Exception as e:      # 通信以外の想定外
                got, err = {}, str(e)
            if err == TIMEUP:
                res.deferred += len(chunk) - len(got)
                if got:
                    save_translations(conn, got)
                    saved_ids.extend(got)
                    res.translated += len(got)
            elif err:
                if got:         # 分けた片方だけ訳せた分は残す
                    save_translations(conn, got)
                    saved_ids.extend(got)
                    res.translated += len(got)
                res.failed += len(chunk) - len(got)
                res.error = err
            else:
                save_translations(conn, got)
                saved_ids.extend(got)
                res.translated += len(got)
                res.failed += len(chunk) - len(got)
            done += len(chunk)
            if progress_cb:
                progress_cb(done, len(rows))
    for i in range(0, len(saved_ids), 500):
        part = saved_ids[i:i + 500]
        for r in conn.execute(
                f"SELECT DISTINCT facility_id FROM review WHERE id IN ({','.join('?' * len(part))})",
                tuple(part)).fetchall():
            res.facility_ids.add(r[0])
    return res


_RETRY_IN = re.compile(r"retry in ([0-9.]+)\s*s", re.I)


def _translate_with_retry(chunk: list, api_key: str, status_cb=None, *,
                         deadline: float | None = None,
                         _splits: int = 0) -> tuple[dict, str]:
    """上限（429・RESOURCE_EXHAUSTED・"Please retry in 40s"）なら言われた秒数
    待ってやり直す。以前は即失敗扱いで、202件が原文のまま残った。

    deadline（time.monotonic の値）を過ぎたら呼ばずに TIMEUP を返す。
    """
    import time  # noqa: PLC0415

    def _late() -> bool:
        return deadline is not None and time.monotonic() >= deadline

    err = ""
    for attempt in range(RETRIES + 1):
        if _late():
            return {}, TIMEUP
        got, err = _translate_batch(chunk, api_key)
        if not err:
            return got, ""
        low = err.lower()
        # 返答の JSON が崩れた（長い返答が途中で切れる等）→ 半分に分けてやり直す。
        # 40件まとめた本番で 120件が「JSONの解析に失敗」になった（2026-12-07）。
        # 分けるのは MAX_SPLITS 回まで。それでも崩れる分は原文のまま残す。
        if "json" in low or "解析" in err or "想定外" in err:
            if len(chunk) <= 1 or _splits >= MAX_SPLITS:
                return {}, err
            if status_cb:
                status_cb(f"返答が崩れたので {len(chunk)} 件を分けて訳し直しています")
            mid = len(chunk) // 2
            g1, e1 = _translate_with_retry(chunk[:mid], api_key, status_cb,
                                           deadline=deadline, _splits=_splits + 1)
            g2, e2 = _translate_with_retry(chunk[mid:], api_key, status_cb,
                                           deadline=deadline, _splits=_splits + 1)
            errs = [e for e in (e1, e2) if e]
            # 本当のエラーを時間切れより優先して返す
            return {**g1, **g2}, next((e for e in errs if e != TIMEUP), errs[0] if errs else "")
        if not ("429" in err or "retry in" in low or "exhausted" in low or "quota" in low):
            return got, err             # 上限以外のエラーは待っても直らない
        if attempt == RETRIES:
            break
        m = _RETRY_IN.search(err)
        wait = float(m.group(1)) + 1 if m else 15.0 * (attempt + 1)
        # 1日の上限（per day・数分以上待てと言われる）は、待っても今日は戻らない。
        # 黙って数分待つより、すぐに理由を返す（2026-12-07「止まってエラーが出ない」）。
        if wait > 120 or "per day" in low or "perday" in low:
            return {}, f"Gemini の1日の上限に達しました（明日以降に続きから訳せます）：{err}"
        if deadline is not None and time.monotonic() + wait >= deadline:
            return {}, TIMEUP            # 待っているうちに時間切れになる
        if status_cb:
            status_cb(f"Gemini の上限のため {wait:.0f} 秒待っています"
                      f"（やり直し {attempt + 1}/{RETRIES} 回目）")
        time.sleep(min(wait, 65.0))
    return {}, err


def save_translations(conn, got: dict, chunk_size: int = 200) -> None:
    """訳をまとめて書く。1件1文だと Turso では件数ぶん往復する
    （1,900件で数分）。CASE で chunk_size 件ずつ1文にする。"""
    items = list(got.items())
    for i in range(0, len(items), chunk_size):
        part = items[i:i + chunk_size]
        case = " ".join("WHEN ? THEN ?" for _ in part)
        args: list = []
        for rid, ja in part:
            args += [rid, ja]
        args += [rid for rid, _ in part]
        conn.execute(
            f"UPDATE review SET text_ja = CASE id {case} END "
            f"WHERE id IN ({','.join('?' * len(part))})", tuple(args))
    if items:
        conn.commit()
