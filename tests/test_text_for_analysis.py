"""分析は原文ではなく「和訳があれば和訳」を読むこと。

英語の本文をそのまま解析すると、トピックも感情も日本語の辞書に当たらず
中立(50点)として数えられ、件数には入るのでスコアを50へ引っ張る。

**別名（AS text）を付け忘れると、列名で読んでいる箇所が KeyError で落ちる。**
テストだけ通って実データで落ちたことがあるので、ここで全経路を1回動かす。
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from src import db

SRC = Path(__file__).resolve().parent.parent / "src"


@pytest.fixture()
def conn(tmp_path):
    c = db.get_conn(tmp_path / "s.db")
    db.init_db(c)
    db.upsert_facility(c, "デモ館", ftype="target")
    db.upsert_facility(c, "競合館", ftype="peer")
    fid = {r["name"]: r["id"] for r in
           c.execute("SELECT id, name FROM facility")}
    for name, n in (("デモ館", 12), ("競合館", 12)):
        for i in range(n):
            c.execute(
                "INSERT INTO review(facility_id, review_id, rating, text,"
                " text_ja, text_lang, review_date) VALUES (?,?,?,?,?,?,?)",
                (fid[name], f"{name}{i}", 5,
                 "The planetarium was great and the exhibits were fun",
                 "プラネタリウムが素晴らしく、展示も充実していて楽しめました",
                 "foreign", f"2026-{(i % 9) + 1:02d}-15"))
    c.commit()
    return c


def test_every_analysis_select_is_aliased():
    """COALESCE を SELECT したら必ず別名を付けること。

    付けないと sqlite の列名が 'COALESCE(r.text_ja, r.text)' になり、
    r["text"] で読んでいる箇所が落ちる。
    """
    bad = []
    for path in list(SRC.glob("*.py")) + list(SRC.glob("*/*.py")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if "COALESCE" not in line or "text_ja" not in line:
                continue
            if line.lstrip().startswith(("#", "--", "*")):
                continue
            if re.search(r"COALESCE\([^)]*text_ja[^)]*\)\s+AS\s+\w+", line):
                continue
            if "TEXT_FOR_ANALYSIS" in line:   # 定数の定義そのもの
                continue
            bad.append(f"{path.name}: {line.strip()}")
    assert bad == [], "別名が無い SELECT:\n" + "\n".join(bad)


def test_the_whole_analysis_runs_on_translated_text(conn):
    """列名で読んでいる箇所を含めて、主要な経路を1回ずつ通す。"""
    from src import (monthly_topics, rare, review_evidence, scoring,
                     text_analysis, timeline, topic_score)

    fid = conn.execute(
        "SELECT id FROM facility WHERE name='デモ館'").fetchone()["id"]

    # どれも例外を出さないこと（別名の付け忘れはここで落ちる）
    res = topic_score.analyze_facility(conn, "デモ館")
    assert not res.empty
    scoring.compute_and_store(conn, fid)
    prof = text_analysis.build_profile(conn, "デモ館")
    assert prof is not None
    rare.extract_from_db(conn, "デモ館")
    series = db.monthly_sentiment_series(conn, fid)
    cps = timeline.detect_change_points(series)
    monthly_topics.shifts_for_change_points(conn, fid, cps)

    ev = review_evidence.build(conn, "デモ館", min_hits=3)
    assert ev, "和訳から話題が取れていない"
    # **和訳が読まれていること。** 原文のままなら英単語が語として出る。
    terms = ev.term_set()
    assert "プラネタリウム" in terms
    assert not {"planetarium", "exhibits"} & terms


def test_scores_move_off_neutral_once_translated(conn):
    """和訳を読んでいれば、中立(50)に貼りつかないこと。"""
    from src import topic_score

    before = topic_score.analyze_facility(conn, "デモ館")
    conn.execute("UPDATE review SET text_ja = NULL")   # 訳を外す
    conn.commit()
    after = topic_score.analyze_facility(conn, "デモ館")

    assert before.weighted_sentiment_100 != pytest.approx(50.0, abs=0.01)
    assert after.weighted_sentiment_100 == pytest.approx(50.0, abs=0.01)


def test_quotes_and_language_stats_still_read_the_original(conn):
    """引用の検証と言語構成は原文を見ること（訳を見たら意味がない）。"""
    from src import reliability

    fn = reliability.funnel(conn, "デモ館")
    assert fn.foreign == 12, "言語構成が和訳を見てしまっている"
