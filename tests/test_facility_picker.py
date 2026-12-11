"""施設選択画面（src/facility_picker.py ＋ src/ui/setup_screen.py）。"""
from __future__ import annotations

import csv
import io
import sqlite3
from pathlib import Path

from src import db
from src import facility_picker as fp

SCREEN = Path("src/ui/setup_screen.py").read_text(encoding="utf-8")


def _conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    db.init_db(c)
    return c


def _fac(c, name, cat="", reviews=()):
    cur = c.execute("INSERT INTO facility(name, category) VALUES(?, ?)", (name, cat))
    fid = cur.lastrowid
    for i, (rating, date, text) in enumerate(reviews):
        c.execute("INSERT INTO review(facility_id, review_id, rating, text, review_date, "
                  "reviewer_name) VALUES(?,?,?,?,?,?)",
                  (fid, f"{name}-{i}", rating, text, date, "実在しそうな名前"))
    return fid


def test_cards_are_loaded_in_one_query_with_count_rating_period():
    c = _conn()
    _fac(c, "A館", "科学館", [(5, "2024-01-03", "よい"), (3, "2026-11-20", "ふつう")])
    _fac(c, "B館")
    cards = fp.load_cards(c)
    a = cards["A館"]
    assert (a.count, a.rating_label, a.period_label) == (2, "4.0", "2024/01〜2026/11")
    b = cards["B館"]
    assert not b.collected and b.count_label == "—" and b.period_label == "—"


def test_samples_shrink_instead_of_refilling():
    """2 のサンプルは選んだぶんだけ 6→5→… と減る（埋め直さない）。"""
    c = _conn()
    for i in range(10):
        _fac(c, f"施設{i}", f"種類{i}", [(4, "2025-01-01", "x")] * (10 - i))
    cards = fp.load_cards(c)
    six = fp.samples(cards, 6)
    assert len(six) == 6
    assert fp.samples(cards, 6, exclude=six[:2]) == six[2:]


def test_samples_prefer_the_named_examples_and_skip_uncollected():
    c = _conn()
    _fac(c, "多摩六都科学館", "科学館", [(4, "2025-01-01", "x")])
    _fac(c, "大きな施設", "科学館", [(4, "2025-01-01", "x")] * 50)
    _fac(c, "ニンテンドーミュージアム", "企業", [])          # 口コミ未取得
    cards = fp.load_cards(c)
    s = fp.samples(cards, 3)
    assert s[0] == "多摩六都科学館"
    assert "ニンテンドーミュージアム" not in s


def test_search_finds_by_reading():
    c = _conn()
    _fac(c, "多摩六都科学館", "", [(4, "2025-01-01", "x")])
    cards = fp.load_cards(c)
    assert fp.find(cards, "たまろくと") == ["多摩六都科学館"]
    assert fp.find(cards, "たまろくと", exclude=["多摩六都科学館"]) == []


def test_run_needs_target_peer_and_no_uncollected():
    c = _conn()
    _fac(c, "A", "", [(4, "2025-01-01", "x")])
    _fac(c, "B", "", [(4, "2025-01-01", "x")])
    _fac(c, "C")
    cards = fp.load_cards(c)
    s = fp.summary(cards, "A", ["B", "C"])
    assert s == {"facilities": 3, "reviews": 2, "uncollected": ["C"]}
    # 画面側：揃うまで「分析する」は押せない
    assert 'ready = bool(target) and bool(peers) and not s["uncollected"]' in SCREEN


def test_csv_has_no_reviewer_names_and_opens_in_excel():
    c = _conn()
    _fac(c, "A館", "", [(5, "2026-01-01", 'とても"よい"')])
    raw = fp.reviews_csv(c, ["A館"])
    assert raw.startswith("﻿".encode("utf-8"))           # Excel 用の BOM
    rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))
    assert rows[0] == list(fp.CSV_COLUMNS)
    assert rows[1][0] == "A館" and rows[1][4] == 'とても"よい"'
    assert "実在しそうな名前" not in raw.decode("utf-8")


def test_screen_never_offers_market_mode():
    """比較は選んだ施設だけ（2026-11-30）。機能とフラグは analysis_mode に残っている。"""
    from src.ui import analysis_mode as am
    assert am.SHOW_MARKET_MODE is False and callable(am._market_mode_cards)
    assert '"an_analysis_type"] = "competitor"' in SCREEN
    assert "market" not in SCREEN


def test_buttons_change_state_in_on_click():
    """`if st.button: ...; st.rerun()` だと押すたびに再描画が2回走る。"""
    # 選ぶ・外す・分析するは on_click。st.rerun() が要るのは、発注（通信を伴うので
    # on_click に入れない）・取り込み後の描き直し（fragment から）・自動で分析へ・
    # 大量取得の確認画面を閉じる、の4つだけ
    assert SCREEN.count("st.rerun()") <= 4
    assert SCREEN.count("on_click=") >= 5


def test_no_mock_only_labels_in_production():
    for s in ("ラフモック", "テスト：", "resetDino", "resetFukui"):
        assert s not in SCREEN
        assert s not in Path("app.py").read_text(encoding="utf-8")


def test_picker_cards_are_cleared_on_writes():
    src = Path("src/ui/data.py").read_text(encoding="utf-8")
    i = src.index("def clear_list_caches")
    assert "picker_cards.clear()" in src[i:]


def test_hit_button_fills_the_whole_card():
    """器だけ重ねても、中のボタンが小さいとクリックは空き地に落ちる
    （2026-12-07 実際にカードを押しても選べなかった）。中身ごと広げる。"""
    assert '[class*="st-key-vbhit_"] [data-testid="stElementContainer"]:has([data-testid="stButton"]) *' in SCREEN
    assert "height:100%!important" in SCREEN


def test_style_only_blocks_take_no_gap():
    """<style> だけの要素が16pxずつ隙間を取り、ヘッダーの上が空いていた。"""
    app = Path("app.py").read_text(encoding="utf-8")
    assert "style:only-child){display:none}" in app


def test_external_candidates_merge_kaizode_and_google_without_duplicates():
    """「福井」で DB の1件しか出なかった（2026-12-09）。KAIZODE（発注済み）と
    Google（新規）も候補に出す。DB にある施設・重複は出さない。"""
    c = _conn()
    _fac(c, "福井県立恐竜博物館", "", [(5, "2025-08-01", "x")])
    cards = fp.load_cards(c)
    ds = [{"dataset_name": "福井県立若狭歴史博物館", "urls": [{"review_count": 520}]}]
    g = [{"name": "福井県立恐竜博物館", "review_count": 14000},           # DB にある
         {"name": "福井市美術館", "review_count": 800, "rating": 4.1,
          "address": "日本、〒918-8004 福井県福井市西木田3丁目8-1", "place_id": "p2",
          "maps_uri": "https://maps/p2"},
         {"name": "福井県立若狭歴史博物館", "review_count": 600}]         # KAIZODE と重複
    ex = fp.external_candidates("福井", cards, ds, g)
    assert [(e.name, e.source) for e in ex] == [
        ("福井県立若狭歴史博物館", "kaizode"), ("福井市美術館", "google")]
    assert ex[0].count_label == "約520"
    assert ex[1].area == "福井県福井市" and ex[1].maps_url == "https://maps/p2"


def test_region_only_queries_ask_google_for_facilities():
    assert fp.google_query("福井") == "福井 観光 施設"
    assert fp.google_query("福井 博物館") == "福井 博物館"


def test_empty_facilities_can_be_deleted_in_bulk():
    """名前だけ登録された施設が「未取得」の候補に残り続けた（2026-12-09）。"""
    c = _conn()
    _fac(c, "取得済み館", "", [(4, "2025-01-01", "x")])
    _fac(c, "名前だけ館")
    assert [n for _, n in db.empty_facilities(c)] == ["名前だけ館"]
    assert db.delete_empty_facilities(c) == 1
    names = [r[0] for r in c.execute("SELECT name FROM facility")]
    assert names == ["取得済み館"]


def test_order_url_uses_the_search_form_with_place_id():
    """KAIZODE は googleMapsUri（?cid=）を 422 で断った（2026-12-09）。実績のある
    検索 URL の形に query_place_id を足す。"""
    from src import places
    u = places.order_url("鈴木大拙館", "ChIJabc")
    assert u.startswith("https://www.google.com/maps/search/?api=1&query=")
    assert u.endswith("&query_place_id=ChIJabc")
    assert "cid=" not in u


def test_large_fetch_asks_before_ordering(monkeypatch):
    """上限での制限はしないが、1万件以上の新規取得は押したあとに確認を出す（2026-12-09）。"""
    from src import kaizode
    from src.ui import setup_screen as ss
    calls = []
    monkeypatch.setattr(ss, "_confirm_large", lambda *a: calls.append("confirm"))
    monkeypatch.setattr(ss, "_start_fetch", lambda *a: calls.append("start"))
    ss._go_fetch(["A"], "A", kaizode.LARGE_FETCH_WARN, then_run=True)
    ss._go_fetch(["A"], "A", kaizode.LARGE_FETCH_WARN - 1, then_run=True)
    assert calls == ["confirm", "start"]
    assert kaizode.DEFAULT_MONTHLY_LIMIT >= 1_000_000      # 実質止めない


def test_facility_overview_is_one_query():
    """施設1件ごとに3回問い合わせ、185施設で555往復になっていた（2026-12-11）。"""
    c = _conn()
    for i in range(30):
        _fac(c, f"館{i}", "", [(4, "2025-01-01", "x"), (5, "2025-06-01", "y")])
    stmts = []
    c.set_trace_callback(lambda q: stmts.append(q) if q.lstrip().upper().startswith("SELECT") else None)
    ov = db.facility_overview(c)
    assert len(ov) == 30 and len(stmts) == 1
    assert ov[0]["口コミ数"] == 2 and ov[0]["平均★"] == 4.5 and ov[0]["期間"] == "2025/01〜2025/06"


def test_translation_cost_preview_does_not_read_texts():
    from src import translate
    c = _conn()
    fid = _fac(c, "A", "", [(4, "2025-01-01", "Great museum " * 10)] * 5)
    translate.mark_languages(c)
    n, chars = translate.pending_stats(c)
    assert n == 5 and chars == 5 * len("Great museum " * 10)
    rows = translate.pending(c)
    assert translate.estimate_cost_from(n, chars) == translate.estimate_cost(rows)
