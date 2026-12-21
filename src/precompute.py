"""口コミを取り込んだ時点で、分析に要る重い計算を済ませておく。

分析のたびに全施設を計算していたのをやめ（2026-12-07）、全施設のデータが
要るのは**スコアの較正の基準**だけになった。その基準は DB に保存済みの
施設ごとのスコア（topic_score_cache）を読む。なので取り込みのたびに、
その施設のぶんを先に作っておけば、分析は選んだ施設の読み出しだけで済む。

    1. 言語判定（通信しない）
    2. 日本語以外の和訳（Gemini。キーが無ければ飛ばす）
    3. 和訳で本文が変わった施設は、保存済みスコアを捨てる
       （保存の鍵が「施設＋口コミ件数」で、和訳しても件数は変わらないため、
        捨てないと和訳前のスコアが使われ続ける）
    4. 施設ごとのスコアを計算して保存（warmup と同じ処理）

呼ぶ場所: 画面からの KAIZODE 取得の直後／毎晩の同期（scripts/precompute.py）。
Streamlit に依存しない。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

from . import db, translate, warmup


@dataclass
class Report:
    marked: int = 0
    translated: int = 0
    translate_failed: int = 0
    translate_error: str = ""
    invalidated: int = 0
    scored: list[str] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)
    remaining: int = 0          # 時間切れで残った施設数（次回に続きから）


def invalidate_scores(conn, facility_ids) -> int:
    """保存済みスコアを捨てる（和訳で本文が変わった施設）。"""
    ids = sorted({int(i) for i in facility_ids if i is not None})
    if not ids:
        return 0
    conn.execute(f"DELETE FROM topic_score_cache WHERE facility_id IN "
                 f"({','.join('?' * len(ids))})", tuple(ids))
    conn.commit()
    return len(ids)


def run(conn, *, names=None, api_key: str = "", budget_s: float | None = None,
        log=print, progress_cb=None, translate_all: bool = False,
        do_translate: bool = True, translate_budget_s: float | None = None) -> Report:
    """names（施設名のリスト）だけ、または None で全施設を事前計算する。

    budget_s を超えたら区切りのいいところで止める。進んだぶんは保存済みなので、
    次に呼べば続きから（GitHub Actions の時間制限・Streamlit の切断対策）。
    """
    t0 = time.time()
    rep = Report()

    def left() -> bool:
        return budget_s is None or (time.time() - t0) < budget_s

    rep.marked = translate.mark_languages(conn, names)
    log(f"言語判定: {rep.marked:,} 件")

    # 和訳は施設を指定したとき（取り込んだ施設・分析する施設）だけ。
    # 全施設（names=None）は translate_all を明示したときに限る
    # （本番で 32,522件・約2,000円になった。2026-12-07）。
    # do_translate=False：画面の中から呼ぶとき（取得の直後）。和訳はこのあとの分析が
    #   時間の上限つきで行うので、ここで画面を何分も止めない（2026-12-21）。
    if do_translate and api_key and left() and (names or translate_all):
        tr = translate.run(conn, api_key, facility_name=names,
                           progress_cb=(lambda i, n: progress_cb("和訳", i, n))
                           if progress_cb else None,
                           budget_s=translate_budget_s)
        rep.translated, rep.translate_failed = tr.translated, tr.failed
        rep.translate_error = tr.error or ""
        rep.invalidated = invalidate_scores(conn, tr.facility_ids)
        log(f"和訳: {tr.translated:,} 件（失敗 {tr.failed:,}）・"
            f"スコアを作り直す施設 {rep.invalidated}"
            + (f"・最後のエラー: {tr.error}" if tr.error else ""))

    todo, n_all = warmup.survey(conn)
    if names:
        want = set(names)
        todo = [t for t in todo if t.name in want]
    done = 0
    while todo and left():
        batch = warmup.next_batch(todo)
        res = warmup.run_batch(conn, batch)
        rep.scored += res.computed
        rep.failed += res.failed
        done += len(batch)
        if progress_cb:
            progress_cb("スコア", done, done + len(todo) - len(batch))
        if not res.advanced:
            break                       # 書けていない。同じ施設を回し続けない
        todo = todo[len(batch):]
    rep.remaining = len(todo)
    log(f"スコア: {len(rep.scored)} 施設を計算・残り {rep.remaining}（全 {n_all} 施設）")
    return rep
