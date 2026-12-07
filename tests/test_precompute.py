"""取り込み時の下ごしらえ（src/precompute.py）。"""
from __future__ import annotations

import sqlite3

from src import db, precompute, translate


def _conn():
    c = sqlite3.connect(":memory:", check_same_thread=False)
    c.row_factory = sqlite3.Row
    db.init_db(c)
    return c


def _fac(c, name, texts):
    fid = c.execute("INSERT INTO facility(name) VALUES(?)", (name,)).lastrowid
    for i, t in enumerate(texts):
        c.execute("INSERT INTO review(facility_id, review_id, rating, text) VALUES(?,?,?,?)",
                  (fid, f"{name}{i}", 4, t))
    return fid


JA = ["展示がとても楽しかった。スタッフも親切でした。"] * 6


def test_scores_are_saved_for_every_facility():
    c = _conn()
    _fac(c, "A", JA)
    _fac(c, "B", JA)
    rep = precompute.run(c, log=lambda *_: None)
    assert sorted(rep.scored) == ["A", "B"] and rep.remaining == 0
    assert c.execute("SELECT COUNT(*) FROM topic_score_cache").fetchone()[0] == 2
    # 2回目は何もしない（保存済み）
    assert precompute.run(c, log=lambda *_: None).scored == []


def test_names_limit_the_work():
    c = _conn()
    _fac(c, "A", JA)
    _fac(c, "B", JA)
    rep = precompute.run(c, names=["A"], log=lambda *_: None)
    assert rep.scored == ["A"]
    assert c.execute("SELECT COUNT(*) FROM review WHERE text_lang IS NULL").fetchone()[0] == 6


def test_translation_throws_away_the_stale_score(monkeypatch):
    """保存の鍵は「施設＋件数」。和訳しても件数は変わらないので、捨てないと
    和訳前（英語＝中立50で数えた）スコアが使われ続ける。"""
    c = _conn()
    fid = _fac(c, "A", JA + ["The staff were rude and the museum was dirty."])
    precompute.run(c, log=lambda *_: None)                      # 和訳前のスコアが入る
    before = c.execute("SELECT topics_json FROM topic_score_cache").fetchone()[0]
    monkeypatch.setattr(translate, "_translate_batch",
                        lambda chunk, k: ({rid: "スタッフの対応が最悪で、館内も汚かった。"
                                           for rid, _ in chunk}, ""))
    # 全施設では訳さない（既定）
    assert precompute.run(c, api_key="k", log=lambda *_: None).translated == 0
    rep = precompute.run(c, names=["A"], api_key="k", log=lambda *_: None)
    assert rep.translated == 1 and rep.invalidated == 1 and rep.scored == ["A"]
    after = c.execute("SELECT topics_json FROM topic_score_cache WHERE facility_id=?",
                      (fid,)).fetchone()[0]
    assert after != before


def test_budget_stops_and_leaves_the_rest():
    c = _conn()
    for i in range(12):
        _fac(c, f"F{i:02d}", JA)
    rep = precompute.run(c, budget_s=0, log=lambda *_: None)
    assert rep.scored == [] and rep.remaining == 12


def test_cost_estimate_scales_with_text():
    from src import translate
    e0 = translate.estimate_cost([])
    assert e0["jpy"] == 0 and e0["calls"] == 0
    rows = [(i, "x" * 250) for i in range(1000)]
    e = translate.estimate_cost(rows)
    assert e["calls"] == 25
    assert 40 < e["jpy"] < 120          # 1,000件・250文字で数十円の水準
