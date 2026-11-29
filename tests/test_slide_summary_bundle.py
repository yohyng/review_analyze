"""保存した生成文が bundle 経由で**全部**画面まで届くこと。

2026-11-29 までの preview._slide_summaries は headline / body / bullets の
3カラムしか読んでいなかった。そのためアプリ経路では、スライド2（全体評価・
カテゴリ別）、3詳細（競合別差分）、5詳細（マトリクス）の生成文が一度も
表示されていなかった。名古屋版は辞書を直接流し込んでいたので気づけなかった。

**slide_summary に列を足したら、ここのテストも落ちる形にしてある。**
"""
from __future__ import annotations

import pytest

from src import db, preview, slide_summary as ss


def _bundle():
    return {
        "target": "デモ美術館", "n_reviews": 500,
        "baseline_label": "全体平均", "scope_label": "市場内",
        "rank": 3, "total_fac": 46, "overall_sentiment": 74.0,
        "topic_names": ["展示", "価格", "接客"],
        "topic_values": [80.0, 40.0, 65.0],
        "overall_topic": {"展示": 60.0, "価格": 55.0, "接客": 60.0},
        "peer_names": ["競合A"],
        "peer_topic_scores": {"競合A": {"展示": 60.0, "価格": 70.0, "接客": 50.0}},
    }


@pytest.fixture()
def conn(tmp_path):
    c = db.get_conn(tmp_path / "s.db")
    db.init_db(c)
    db.upsert_facility(c, "デモ美術館", ftype="target")
    return c


def test_every_summary_field_reaches_the_bundle(conn):
    b = _bundle()
    saved = ss.Summary(
        slide="slide2_market_position",
        headline="見出し", body="本文",
        bullets=["箇条書き1"],
        categories={"コンテンツ": "コンテンツの要約。"},
        overall="全体評価の本文。",
        peers=[{"name": "競合A", "headline": "見立て"}],
        matrix={"コンテンツ": {"強み": "強み"}},
        plans=[{"name": "方向性A", "seen": "s", "change": "c", "question": "q"}],
        foundation=[{"title": "基盤", "detail": "中身"}],
    )
    ss.save(conn, "デモ美術館", "slide2_market_position", b, saved)

    got = preview._slide_summaries(conn, "デモ美術館")["slide2_market_position"]
    assert got["headline"] == "見出し"
    assert got["body"] == "本文"
    assert got["bullets"] == ["箇条書き1"]
    assert got["categories"] == {"コンテンツ": "コンテンツの要約。"}
    assert got["overall"] == "全体評価の本文。"
    assert got["peers"] == [{"name": "競合A", "headline": "見立て"}]
    assert got["matrix"] == {"コンテンツ": {"強み": "強み"}}
    assert got["plans"] == [{"name": "方向性A", "seen": "s",
                             "change": "c", "question": "q"}]
    assert got["foundation"] == [{"title": "基盤", "detail": "中身"}]


def test_bundle_keys_cover_every_stored_column(conn):
    """保存している列が、読み出し側の対応表から漏れていないこと。"""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(slide_summary)")}
    mapped = ({c for c, _ in preview._SUMMARY_TEXT_COLS}
              | {c for c, _, _ in preview._SUMMARY_JSON_COLS})
    # 鍵とタイムスタンプは文章ではないので対象外。
    meta = {"facility_id", "slide", "fact_hash", "model", "created_at"}
    assert cols - meta - mapped == set()


def test_missing_summary_is_an_empty_dict(conn):
    assert preview._slide_summaries(conn, "デモ美術館") == {}
