"""日本語以外の口コミを和訳して分析に乗せる。

除外ではなく和訳を選んだ理由は src/translate.py の冒頭に書いてある。
ここで守るのは:
  - 言語判定は**通信しない**（キーが無くても「何件が訳待ちか」は分かる）
  - 同じ口コミを2回訳さない（課金される）
  - 別の口コミに訳を書き込まない
  - 原文を書き換えない
"""
from __future__ import annotations

import pytest

from src import db, translate as tr


@pytest.fixture()
def conn(tmp_path):
    c = db.get_conn(tmp_path / "s.db")
    db.init_db(c)
    db.upsert_facility(c, "デモ館", ftype="target")
    return c


def _add(conn, texts):
    fid = conn.execute(
        "SELECT id FROM facility WHERE name='デモ館'").fetchone()["id"]
    for i, t in enumerate(texts):
        conn.execute("INSERT INTO review(facility_id, review_id, rating, text,"
                     " review_date) VALUES (?,?,?,?,?)",
                     (fid, f"r{i}", 5, t, "2026-01-15"))
    conn.commit()


def _ids(conn):
    return [r["id"] for r in conn.execute("SELECT id FROM review ORDER BY id")]


def _fake(monkeypatch, mapping=None, err=""):
    """id → 訳 を返す偽の LLM。呼ばれた回数と内容を記録する。"""
    from src import llm

    calls: list = []

    def _call(prompt, api_key, **kw):
        calls.append(prompt)
        if err:
            return None, err
        out = []
        for rid, ja in (mapping or {}).items():
            if f'"id": {rid}' in prompt:
                out.append({"id": rid, "ja": ja})
        return {"translations": out}, ""

    monkeypatch.setattr(llm, "call_json", _call)
    return calls


def test_language_marking_does_not_call_the_api(conn, monkeypatch):
    """判定は文字種だけ。キーが無くても訳待ち件数が分かる。"""
    calls = _fake(monkeypatch)
    _add(conn, ["プラネタリウムがよかった", "The planetarium was great", "👍"])

    res = tr.run(conn, "")          # キー無し
    assert calls == []
    assert res.scanned == 3
    assert res.needed == 1          # 英語の1件だけ（絵文字は訳す中身が無い）
    assert res.translated == 0

    langs = {r["text"]: r["text_lang"] for r in
             conn.execute("SELECT text, text_lang FROM review")}
    assert langs["プラネタリウムがよかった"] == "ja"
    assert langs["The planetarium was great"] == "foreign"
    assert langs["👍"] == "symbols"


def test_translation_is_stored_without_touching_the_original(conn, monkeypatch):
    _add(conn, ["The planetarium was great"])
    rid = _ids(conn)[0]
    _fake(monkeypatch, {rid: "プラネタリウムが素晴らしかった"})

    res = tr.run(conn, "KEY")
    assert res.translated == 1 and res.failed == 0
    row = conn.execute("SELECT text, text_ja FROM review").fetchone()
    assert row["text"] == "The planetarium was great"       # 原文は不変
    assert row["text_ja"] == "プラネタリウムが素晴らしかった"


def test_the_same_review_is_not_translated_twice(conn, monkeypatch):
    """訳は text_ja に残る。2回目は課金されない。"""
    _add(conn, ["The planetarium was great"])
    rid = _ids(conn)[0]
    calls = _fake(monkeypatch, {rid: "プラネタリウムが素晴らしかった"})

    tr.run(conn, "KEY")
    assert len(calls) == 1
    second = tr.run(conn, "KEY")
    assert len(calls) == 1          # 増えない
    assert second.needed == 0 and second.translated == 0


def test_japanese_reviews_are_never_sent(conn, monkeypatch):
    calls = _fake(monkeypatch)
    _add(conn, ["プラネタリウムがよかった"] * 5)
    res = tr.run(conn, "KEY")
    assert calls == [] and res.needed == 0


def test_an_unknown_id_in_the_response_is_discarded(conn, monkeypatch):
    """別の口コミに訳を書き込ませない。"""
    _add(conn, ["The planetarium was great", "とてもよかった"])
    en_id, ja_id = _ids(conn)
    _fake(monkeypatch, {en_id: "プラネタリウムが素晴らしかった",
                        ja_id: "書き込まれてはいけない"})

    tr.run(conn, "KEY")
    rows = {r["id"]: r["text_ja"] for r in
            conn.execute("SELECT id, text_ja FROM review")}
    assert rows[en_id] == "プラネタリウムが素晴らしかった"
    assert rows[ja_id] is None


def test_a_failed_batch_is_counted_and_retried_next_time(conn, monkeypatch):
    _add(conn, ["The planetarium was great"])
    _fake(monkeypatch, err="API エラー")

    res = tr.run(conn, "KEY")
    assert res.failed == 1 and res.translated == 0 and res.error
    assert not res
    # 訳が入っていないので、次回また対象になる（取りこぼさない）
    assert len(tr.pending(conn)) == 1


def test_batches_are_split(conn, monkeypatch):
    _add(conn, [f"English review number {i}" for i in range(25)])
    ids = _ids(conn)
    calls = _fake(monkeypatch, {i: f"英語の口コミ {i}" for i in ids})

    res = tr.run(conn, "KEY", batch=10)
    assert len(calls) == 3           # 10 + 10 + 5
    assert res.translated == 25


def test_long_reviews_are_cut_before_being_sent(conn, monkeypatch):
    _add(conn, ["word " * 2000])
    calls = _fake(monkeypatch)
    tr.run(conn, "KEY")
    assert len(calls) == 1
    assert len(calls[0]) < tr.MAX_CHARS + 2000


def test_analysis_reads_the_translation_not_the_original(conn, monkeypatch):
    """スコア計算が訳を読むこと。ここが肝で、読まないと中立のまま。"""
    from src import topic_score

    _add(conn, ["The staff were rude and it was very unpleasant"] * 5)
    rid = _ids(conn)
    _fake(monkeypatch, {i: "スタッフの対応がひどく、とても不快だった" for i in rid})
    tr.run(conn, "KEY")

    res = topic_score.analyze_facility(conn, "デモ館")
    # 日本語のネガ語に当たるので、中立(50)から下へ動く
    assert res.weighted_sentiment_100 < 50.0


def test_peers_are_translated_too(conn, monkeypatch):
    """比較施設の英語の口コミも訳す。訳さないと比較施設だけ中立のまま。"""
    db.upsert_facility(conn, "競合館", ftype="comparison")
    _add(conn, ["The planetarium was great"])
    peer = conn.execute("SELECT id FROM facility WHERE name='競合館'").fetchone()["id"]
    conn.execute("INSERT INTO review(facility_id, review_id, rating, text, review_date)"
                 " VALUES (?,?,?,?,?)", (peer, "p1", 2, "The staff were rude", "2026-01-15"))
    conn.commit()
    ids = _ids(conn)
    _fake(monkeypatch, {i: "訳" for i in ids})
    res = tr.run(conn, "KEY", facility_name=["デモ館", "競合館"])
    assert res.translated == 2


def test_other_facilities_are_not_translated(conn, monkeypatch):
    """指定していない施設は訳さない（課金しない）。"""
    db.upsert_facility(conn, "無関係館", ftype="comparison")
    other = conn.execute("SELECT id FROM facility WHERE name='無関係館'").fetchone()["id"]
    conn.execute("INSERT INTO review(facility_id, review_id, rating, text, review_date)"
                 " VALUES (?,?,?,?,?)", (other, "o1", 2, "Not related", "2026-01-15"))
    conn.commit()
    calls = _fake(monkeypatch, {})
    tr.run(conn, "KEY", facility_name=["デモ館"])
    assert calls == []
