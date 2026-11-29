"""変化点の月に「どの話題が増えたか」の集計。

名古屋市科学館では手作業で集計していた（2026-04 のプラネタリウム 47.2% ←
29.1% など）。コードで同じことをやる以上、**割合で見る／少数の語を拾わない／
原因を出さない**の3つが守られていることを確かめる。
"""
from __future__ import annotations

import pytest

from src import db, monthly_topics as mt


@pytest.fixture()
def conn(tmp_path):
    c = db.get_conn(tmp_path / "s.db")
    db.init_db(c)
    db.upsert_facility(c, "デモ館", ftype="target")
    return c


def _fid(conn):
    return conn.execute("SELECT id FROM facility WHERE name='デモ館'").fetchone()["id"]


def _add(conn, ym: str, texts: list, day: str = "15"):
    fid = _fid(conn)
    for i, t in enumerate(texts):
        conn.execute(
            "INSERT INTO review(facility_id, rating, text, review_date) "
            "VALUES (?,?,?,?)", (fid, 4, t, f"{ym}-{day}"))
    conn.commit()


def test_counts_the_share_of_reviews_not_the_number_of_words(conn):
    """1件の口コミに同じ語が5回出ても1件として数える（言及率）。"""
    _add(conn, "2026-01", ["プラネタリウム " * 5 + "よかった"] + ["展示がよい"] * 9)
    _add(conn, "2026-02", ["展示がよい"] * 10)
    _add(conn, "2026-03", ["展示がよい"] * 10)

    got = mt.shifts_for_month(conn, _fid(conn), "2026-01")
    assert got is not None
    hit = {s.term: s for s in got.shifts}
    assert "プラネタリウム" not in hit     # 1件しか無い語は拾わない


def test_picks_up_a_topic_that_really_moved(conn):
    """その月に増えた話題が、増えた向きで返ること。"""
    _add(conn, "2026-01", ["展示がよい"] * 20)
    _add(conn, "2026-02", ["プラネタリウムが混雑していた"] * 12 + ["展示がよい"] * 8)
    _add(conn, "2026-03", ["展示がよい"] * 20)

    got = mt.shifts_for_month(conn, _fid(conn), "2026-02")
    assert got is not None
    hit = {s.term: s for s in got.shifts}
    assert "プラネタリウム" in hit
    s = hit["プラネタリウム"]
    assert s.direction == "増"
    assert s.rate == pytest.approx(0.6)
    assert s.base_rate == pytest.approx(0.0)
    assert s.hits == 12


def test_the_month_itself_is_not_part_of_its_own_baseline(conn):
    """比較期間に当月を含めると、差が薄まって何も拾えなくなる。"""
    _add(conn, "2026-01", ["展示がよい"] * 20)
    _add(conn, "2026-02", ["プラネタリウムが混雑"] * 20)
    _add(conn, "2026-03", ["展示がよい"] * 20)

    got = mt.shifts_for_month(conn, _fid(conn), "2026-02")
    assert "2026-02" not in got.base_months
    assert got.n_base_reviews == 40


def test_small_months_are_skipped(conn):
    """口コミが数件の月は、1件のぶれで言及率が大きく動くので集計しない。"""
    _add(conn, "2026-01", ["展示がよい"] * 20)
    _add(conn, "2026-02", ["プラネタリウム"] * 2)
    assert mt.shifts_for_month(conn, _fid(conn), "2026-02") is None


def test_a_month_with_no_neighbours_is_skipped(conn):
    _add(conn, "2026-02", ["プラネタリウムがよい"] * 20)
    assert mt.shifts_for_month(conn, _fid(conn), "2026-02") is None


def test_function_words_do_not_crowd_out_the_topics(conn):
    """「みる」「られる」のような語を話題として返さない。"""
    _add(conn, "2026-01", ["展示がよい"] * 20)
    _add(conn, "2026-02",
         ["プラネタリウムをみることができて、とてもよかったと思われる"] * 20)
    _add(conn, "2026-03", ["展示がよい"] * 20)

    got = mt.shifts_for_month(conn, _fid(conn), "2026-02")
    terms = {s.term for s in got.shifts}
    assert "プラネタリウム" in terms
    assert not terms & {"みる", "られる", "思う", "こと", "とても"}


def test_facts_hide_the_raw_ratios_behind_percentages(conn):
    """生の小数を渡すと本文に 0.472 のような値が書かれる。"""
    _add(conn, "2026-01", ["展示がよい"] * 20)
    _add(conn, "2026-02", ["プラネタリウムが混雑"] * 12 + ["展示がよい"] * 8)
    _add(conn, "2026-03", ["展示がよい"] * 20)

    f = mt.shifts_for_month(conn, _fid(conn), "2026-02").as_facts()
    assert f["月"] == "2026-02"
    row = next(r for r in f["言及率が動いた話題"] if r["語"] == "プラネタリウム")
    assert row["その月の言及率"] == "60.0%"
    assert row["前後の月の言及率"] == "0.0%"
    # **原因は出さない。** 向きと割合までが事実。
    assert set(row) == {"語", "向き", "その月の言及率",
                        "前後の月の言及率", "その月の件数"}


def test_change_points_are_read_in_one_pass(conn):
    """変化点が3つあっても口コミの読み込みは1回。"""
    for ym in ("2026-01", "2026-02", "2026-03", "2026-04", "2026-05"):
        _add(conn, ym, ["展示がよい"] * 20)
    _add(conn, "2026-03", ["プラネタリウムが混雑"] * 20)

    calls: list = []
    real = mt._reviews_by_month

    def counting(*a, **k):
        calls.append(1)
        return real(*a, **k)

    mt._reviews_by_month = counting
    try:
        got = mt.shifts_for_change_points(
            conn, _fid(conn),
            [{"ym": "2026-02"}, {"ym": "2026-03"}, {"ym": "2026-04"}])
    finally:
        mt._reviews_by_month = real
    assert len(calls) == 1
    assert set(got) == {"2026-02", "2026-03", "2026-04"}


def test_timeline_facts_carry_the_shifts():
    """渡されていれば要約の材料に入り、無ければキー自体を出さない。"""
    from src import slide_summary as ss

    base = {"target": "デモ館", "monthly_series": [], "change_points": []}
    assert "話題の増減" not in ss.facts_for("slide4_timeline", base)

    got = ss.facts_for("slide4_timeline",
                       {**base, "topic_shifts": {"2026-02": {"月": "2026-02"}}})
    assert got["話題の増減"] == [{"月": "2026-02"}]


def test_topic_terms_are_cached(conn):
    """同じ本文を二度解析しない。変化点3件で約900本文を読むため。"""
    from src import text_analysis as ta

    ta.clear_token_cache()
    txt = "プラネタリウムが混雑していて、展示をゆっくり見られなかった"
    first = ta.topic_terms(txt)
    assert first and ta.topic_terms(txt) == first

    calls: list = []
    real = ta._topic_vocab

    def counting(t):
        calls.append(t)
        return real(t)

    ta._topic_vocab = counting
    try:
        assert ta.topic_terms(txt) == first
    finally:
        ta._topic_vocab = real
    assert calls == []


def test_topic_terms_returns_a_copy(conn):
    """呼び出し側がキャッシュを壊せないこと。"""
    from src import text_analysis as ta

    ta.clear_token_cache()
    txt = "プラネタリウムと展示がよかった"
    got = ta.topic_terms(txt)
    got.append("ねつ造")
    assert "ねつ造" not in ta.topic_terms(txt)
