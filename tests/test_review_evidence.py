"""施設全体の「口コミから測れる事実」。

要約に具体を書かせるための材料。原文をまとめて渡す代わりに、言及率・平均★・
短い抜粋を渡す。**渡したものは全部あとから照合できる**ことが要点なので、
加工しない／捏造を見つけられる、の2つを守る。
"""
from __future__ import annotations

import pytest

from src import db, review_evidence as rev


@pytest.fixture()
def conn(tmp_path):
    c = db.get_conn(tmp_path / "s.db")
    db.init_db(c)
    db.upsert_facility(c, "デモ館", ftype="target")
    return c


def _add(conn, rows):
    fid = conn.execute(
        "SELECT id FROM facility WHERE name='デモ館'").fetchone()["id"]
    for rating, text in rows:
        conn.execute("INSERT INTO review(facility_id, rating, text, review_date)"
                     " VALUES (?,?,?,?)", (fid, rating, text, "2026-01-15"))
    conn.commit()


def test_mention_rate_is_the_share_of_reviews(conn):
    _add(conn, [(5, "プラネタリウムがよかった")] * 6 + [(3, "展示が少ない")] * 4)
    ev = rev.build(conn, "デモ館", min_hits=3)
    hit = {t.term: t for t in ev.terms}
    assert ev.total == 10
    assert hit["プラネタリウム"].rate == pytest.approx(0.6)
    assert hit["プラネタリウム"].hits == 6


def test_average_rating_per_term_shows_a_popular_but_weak_topic(conn):
    """「話題だが評価は低い」が見えること。これが無いと論点が選べない。"""
    _add(conn, [(2, "チケットの列が長い")] * 5 + [(5, "展示が充実している")] * 5)
    hit = {t.term: t for t in rev.build(conn, "デモ館", min_hits=3).terms}
    assert hit["チケット"].rating_mean == pytest.approx(2.0)
    assert hit["展示"].rating_mean == pytest.approx(5.0)


def test_excerpts_are_the_original_text_not_a_paraphrase(conn):
    """抜粋は原文そのまま。切る以外の加工をしない（照合できなくなる）。"""
    body = "プラネタリウムの座席が足りず、整理券を取れなかった。"
    _add(conn, [(3, body)] * 5)
    ev = rev.build(conn, "デモ館", min_hits=3)
    got = {t.term: t for t in ev.terms}["プラネタリウム"].excerpts[0]
    assert got == body


def test_long_excerpts_are_cut_at_a_sentence_break():
    long = "プラネタリウムがよかった。" * 20
    got = rev.clip(long, 40)
    assert len(got) <= 40
    assert got.endswith("。")
    assert long.startswith(got)


def test_clip_marks_where_it_had_to_cut_mid_sentence():
    got = rev.clip("あ" * 100, 20)
    assert got == "あ" * 20 + "…"


def test_excerpts_prefer_something_with_content(conn):
    """短い順にすると「良い場所」のような断片ばかりになる。"""
    _add(conn, [(5, "展示良い"), (5, "展示◎"), (5, "展示が充実"),
                (5, "2Fから6Fまで展示のテーマが分かれていて一日楽しめる"),
                (5, "展示品が豊富で、解説も分かりやすかった")])
    ev = rev.build(conn, "デモ館", min_hits=3, per_term=2)
    got = {t.term: t for t in ev.terms}["展示"].excerpts
    assert all(len(e) > 10 for e in got), got


def test_a_fresh_review_is_preferred_over_one_already_quoted(conn):
    """長い口コミは上位語をいくつも含む。別の候補があるならそちらを使う。

    使い回しを完全に禁じると、口コミの種類が少ない施設で抜粋が空になる
    （下のテスト）。**別の候補があるときに限って避ける。**
    """
    both = "プラネタリウムと展示のどちらも楽しめる、満足度の高い科学館でした"
    _add(conn, [(5, both)] * 5
         + [(5, "プラネタリウムの生解説がとてもよかったです")] * 5
         + [(5, "展示の数が多く、半日では回りきれませんでした")] * 5)
    ev = rev.build(conn, "デモ館", min_hits=3, per_term=1)
    hit = {t.term: t.excerpts for t in ev.terms}
    # 両方に同じ本文を使わない。どちらが both を取るかは長さ順で決まる
    # （中身のあるものを優先するため）ので、そこは問わない。
    assert hit["プラネタリウム"] != hit["展示"]
    assert both in (hit["プラネタリウム"] + hit["展示"])
    assert len({*hit["プラネタリウム"], *hit["展示"]}) == 2


def test_rare_terms_are_not_passed(conn):
    """1〜2件の語は、ぶれで言及率が大きく動く。"""
    _add(conn, [(5, "展示がよい")] * 20 + [(5, "ヘリポートがあった")])
    terms = {t.term for t in rev.build(conn, "デモ館", min_hits=5).terms}
    assert "展示" in terms and "ヘリポート" not in terms


def test_a_translated_review_is_quoted_in_japanese(conn):
    """日本語以外の口コミも対象にする。訳があればその訳を引く。

    2026-11-30 に方針を変えた。以前は言語で引用から外していたが、
    それは「対象にしない」ことだった。translate.py が text_ja に訳を
    入れるので、引用はそこから出す。
    """
    _add(conn, [(5, "The planetarium was great and the exhibits were fun")] * 5)
    conn.execute("UPDATE review SET text_lang='foreign', "
                 "text_ja='プラネタリウムが素晴らしく、展示も楽しめました'")
    conn.commit()

    ev = rev.build(conn, "デモ館", min_hits=3)
    hit = {t.term: t for t in ev.terms}
    assert "プラネタリウム" in hit
    assert hit["プラネタリウム"].excerpts == [
        "プラネタリウムが素晴らしく、展示も楽しめました"]


def test_an_untranslated_foreign_review_is_still_quoted(conn):
    """訳が無ければ原文を引く。黙って落とさない。"""
    body = "The planetarium was great and the exhibits were fun"
    _add(conn, [(5, body)] * 5)
    conn.execute("UPDATE review SET text_lang='foreign'")
    conn.commit()

    ev = rev.build(conn, "デモ館", min_hits=3)
    quoted = [e for t in ev.terms for e in t.excerpts]
    assert body in quoted


def test_reviews_with_nothing_to_say_are_not_quoted(conn):
    """「👍」のような実質無内容のものは引用に出さない。"""
    _add(conn, [(5, "👍")] * 5 + [(5, "プラネタリウムと展示がよかったです")] * 5)
    conn.execute("UPDATE review SET text_lang='symbols' WHERE text='👍'")
    conn.commit()

    ev = rev.build(conn, "デモ館", min_hits=3)
    for t in ev.terms:
        assert "👍" not in t.excerpts


def test_no_reviews_gives_an_empty_evidence(conn):
    ev = rev.build(conn, "デモ館")
    assert not ev and ev.terms == [] and ev.total == 0


def test_facts_do_not_expose_raw_ratios(conn):
    _add(conn, [(4, "プラネタリウムがよかった")] * 6 + [(4, "展示が少ない")] * 4)
    f = rev.build(conn, "デモ館", min_hits=3).as_facts()
    row = next(r for r in f["話題"] if r["語"] == "プラネタリウム")
    assert row["言及率"] == "60.0%"
    # **解釈は出さない。** 語・割合・件数・平均★・原文までが事実。
    assert set(row) <= {"語", "言及率", "件数", "その語を含む口コミの平均★", "抜粋"}


# ── 検証のための照合 ───────────────────────────────────────────── #
def test_unknown_terms_catches_a_topic_we_never_passed(conn):
    """渡していない語が「」で出ていれば、口コミに無い話題を書いている。"""
    _add(conn, [(5, "プラネタリウムがよかった")] * 6 + [(4, "展示が少ない")] * 4)
    ev = rev.build(conn, "デモ館", min_hits=3)

    ok = "「プラネタリウム」への言及が多い。"
    assert rev.unknown_terms(ok, ev) == []

    bad = "「VRシアター」と「プラネタリウム」が人気。"
    assert rev.unknown_terms(bad, ev) == ["VRシアター"]


def test_a_term_still_gets_an_excerpt_when_reviews_are_all_the_same(conn):
    """口コミの種類が少ない施設で、後ろの語の抜粋が空にならないこと。

    重複排除を絶対にすると、同じ本文が複数の語に該当する施設では
    最初の語が1件を取り、残りの語が全部空になる。
    """
    body = "プラネタリウムの座席が足りず、整理券を取れなかった。"
    _add(conn, [(3, body)] * 5)
    ev = rev.build(conn, "デモ館", min_hits=3)
    assert ev.terms
    for t in ev.terms:
        # 候補が1種類しか無いので、全部の語が同じ本文を引く。
        # **空にはしない。** ただし同じ語の中で重複もさせない。
        assert t.excerpts == [body], t.term
