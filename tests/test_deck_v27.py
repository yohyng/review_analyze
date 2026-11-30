"""利用部門の仕上げ版（20261127版）を HTML で再現する仕組み。

デッキごとの指定（並び・ページ名・リード文・注記・新しいページの中身）を
bundle のキーで受け、指定が無ければアプリの既定どおりに描く。
**指定が無いときに既定の見た目が変わらない**ことも合わせて確かめる。
"""
from __future__ import annotations

from src import slides


def _b(**over):
    b = {"target": "デモ館", "period_label": "2023/11〜2026/11",
         "n_reviews": 100, "reliability": {"total": 100, "with_text": 100,
                                           "usable": 90, "rating_mean": 4.2,
                                           "rating_lo": 4.1, "rating_hi": 4.3,
                                           "pos_rate": .8, "n_rated": 100}}
    b.update(over)
    return b


def test_deck_order_fixes_the_page_list():
    b = _b(deck_order=["slide_cover", "slide0_disclaimer", "slide_appendix_data"])
    pages = slides.deck(b)
    assert len(pages) == 3
    assert slides.deck_size(b) == 3
    assert "APPENDIX" in pages[2]


def test_title_override_and_period_only_meta():
    b = _b(deck_titles={"slide4_timeline": {"num": "4", "title": "時間軸分析（改）"}},
           deck_meta_period_only=True)
    h = slides._hdr(b, "slide4_timeline", "4", "時間軸分析", "比較範囲：市場内")
    assert "時間軸分析（改）" in h
    assert "分析期間：2023/11〜2026/11" in h
    assert "比較範囲" not in h


def test_without_overrides_the_header_is_the_app_default():
    h = slides._hdr(_b(), "slide4_timeline", "4", "時間軸分析", "分析期間：x")
    assert "時間軸分析" in h and "分析期間：x" in h


def test_lead_and_note_overrides():
    b = _b(deck_leads={"slide8_vision": "差し替えたリード"},
           deck_notes={"slide8_vision": "※差し替えた注記"})
    assert slides._lead_text("slide8_vision", b) == "差し替えたリード"
    assert slides._note(b, "slide8_vision", "既定") == "※差し替えた注記"
    assert slides._note(_b(), "slide8_vision", "既定") == "既定"


def test_voice_cards_v2_show_quote_verbatim():
    card = {"kind": "重大な不満", "title": "見出し", "summary": "要約",
            "quote_lang": "英語", "quote": "We found out that Museum was closed.",
            "implication": "示唆", "source": "Sheet1 / F1", "date": "2026-06-04"}
    html = slides.slide6_voices(_b(voice_cards=[card]))
    for t in ("重大な不満", "見出し", "口コミ要約", "原文抜粋",
              "We found out that Museum was closed.", "企画への示唆",
              "出典：Sheet1 / F1", "2026-06-04"):
        assert t in html, t


def test_discussion_v2_has_both_columns_and_three_rows_per_card():
    c = {"icon": "planet", "title": "強化1", "seen": "見えた", "proposal": "施策",
         "question": "問い？"}
    html = slides.slide7_discussion(_b(discussion_cards={
        "strengthen": [c], "improve": [dict(c, title="改善1")]}))
    for t in ("強化すべきポイント", "改善すべきポイント", "強化1", "改善1",
              "口コミから見えたこと", "提案する施策", "議論したいこと"):
        assert t in html, t
    assert "<svg" in html                       # アイコン


def test_vision_v2_keeps_three_plans_and_foundation():
    plan = {"icon": "flask", "name": "案", "seen": "s",
            "shift": "「前」から\n「後」へ", "change": "c", "question": "q？"}
    html = slides.slide8_vision(_b(vision_v2={
        "overall": "まとめ", "plans": [plan] * 5,
        "foundation": [{"icon": "route", "title": "基盤", "detail": "中身"}]}))
    assert html.count("「前」から") == 3        # 4案目以降は出さない
    assert "共通して必要な基盤整備" in html and "基盤" in html
    assert "全体まとめ" in html


def test_appendix_numbers_come_from_the_bundle():
    html = slides.slide_appendix_data(_b(
        facility_counts=[("デモ館", 100), ("競合館", 40)],
        data_range="2023/11/20 ～ 2026/11/19"))
    assert "2施設・140件" in html
    assert "4.20" in html and "4.10–4.30" in html    # 平均星と95%区間
    assert "80.0%" in html                            # 星4・5
    assert "90件" in html                              # 観点判定に使えた件数


def test_accent_cover():
    html = slides.slide_cover(_b(deck_cover_style="accent", report_date="2026.11.27"))
    assert "2026.11.27" in html and "β版" in html and "デモ館" in html


def test_standard_titles_only_in_competitor_mode():
    """市場全体と比べるモードで「指定競合との比較」と書かない。"""
    comp = slides._hdr(_b(comparison_scope="competitor"), "slide2_market_position",
                       "2", "市場内ポジション")
    market = slides._hdr(_b(comparison_scope="market"), "slide2_market_position",
                         "2", "市場内ポジション")
    assert "指定競合との比較 1（全体評価）" in comp
    assert "市場内ポジション" in market and "指定競合" not in market


def test_page1_keeps_its_own_period():
    """施設・基本情報は対象施設だけの期間。比較施設の期間に置き換えない。"""
    h = slides._hdr(_b(period_label_scope="2021/1〜2026/5"), "slide1_facility_info",
                    "1", "施設・基本情報", "分析期間：2024/3〜2024/9")
    assert "2024/3〜2024/9" in h and "2021/1" not in h
