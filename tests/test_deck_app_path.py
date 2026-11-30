"""新レイアウト（20261127版）がアプリ経路だけで埋まること。

名古屋版は手書きの文章で作ったが、アプリでは生成結果から同じ形を組む。
ここでは LLM をスタブにして、受け取り側の**守り**を確かめる:
  - 口コミの抜粋は原文にあるものだけ（無ければ原文の先頭に差し替える）
  - 時間軸の行は変化点の数まで
  - 知らないアイコンは既定に差し替える
  - 弱み1位への対応の前置きはコードが付ける
"""
from __future__ import annotations

from src import slide_summary as ss


class _V:
    def __init__(self, q, raw):
        self.quadrant, self.raw, self.quote, self.rating = q, raw, "", 4


def _b(**over):
    b = {"target": "デモ館", "n_reviews": 100,
         "topic_names": ["展示", "信頼度", "料金の適正さ"],
         "topic_values": [70.0, 40.0, 60.0],
         "overall_topic": {"展示": 60.0, "信頼度": 55.0, "料金の適正さ": 50.0},
         "topic_salience": {"信頼度": 0.8, "展示": 20.0, "料金の適正さ": 5.0},
         "change_points": [{"ym": "2026-01"}, {"ym": "2026-04"}],
         "voices": [_V("維持すべき価値", "展示がとても充実していて、大人も楽しめました。"),
                    _V("重大な不満", "We found out that Museum was closed.")]}
    b.update(over)
    return b


def _fake(monkeypatch, payload):
    from src import llm
    monkeypatch.setattr(llm, "call_json", lambda *a, **k: (payload, ""))


def test_voice_excerpt_must_be_verbatim(monkeypatch):
    _fake(monkeypatch, {"cards": [
        {"title": "見出し", "summary": "要約。", "excerpt": "大人も楽しめました",
         "implication": "示唆する。"},
        {"title": "見出し", "summary": "要約。", "excerpt": "捏造された抜粋",
         "implication": "示唆する。"}]})
    s, err = ss.generate("slide6_voices", _b(), "KEY")
    assert not err
    c0, c1 = s.data["cards"]
    assert c0["quote"] == "〔前略〕大人も楽しめました〔後略〕"
    # 原文に無い抜粋は使わず、原文そのものに差し替える
    assert "捏造" not in c1["quote"]
    assert c1["quote"].startswith("We found out")
    # 区分は選んだ側のもの。LLM に書き換えさせない
    assert [c["kind"] for c in s.data["cards"]] == ["維持すべき価値", "重大な不満"]
    assert c1["quote_lang"] == "日本語以外"


def test_timeline_rows_never_exceed_change_points(monkeypatch):
    _fake(monkeypatch, {"headline": "全体。", "points": [
        {"when": f"2026年{m}月", "label": "l", "text": "t"} for m in (1, 4, 6, 9)]})
    s, err = ss.generate("slide4_timeline", _b(), "KEY")
    assert not err and len(s.data["points"]) == 2      # 変化点は2つ


def test_discussion_icons_and_band_tag(monkeypatch):
    c = lambda ic: {"title": "t\\n2", "seen": "s", "proposal": "p", "question": "q？", "icon": ic}
    _fake(monkeypatch, {"strengthen": [c("planet"), c("???")], "improve": [c("route")],
                        "band": c("shield")})
    s, err = ss.generate("slide7_discussion", _b(), "KEY")
    assert not err
    assert s.data["strengthen"][1]["icon"] in ss.ICONS
    assert s.data["band"]["tag"] == "弱み1位「信頼度」への対応"


def test_discussion_facts_carry_weakness_mention_rate():
    """言及が少ない弱みは「語られていない」と書かせるため、言及率を渡す。"""
    f = ss.facts_for("slide7_discussion", _b())
    assert f["弱み1位"] == "信頼度"
    assert f["弱みの言及率（全文に占める割合）"]["信頼度"] == "0.8%"


def test_generated_pages_render_in_the_new_layout(monkeypatch):
    from src import slides
    b = _b(comparison_scope="competitor", period_label="2023/11〜2026/11",
           slide_summaries={
               "slide6_voices": {"cards": [{"kind": "重大な不満", "title": "見出し",
                                            "summary": "要約", "quote": "原文",
                                            "quote_lang": "日本語", "implication": "示唆"}]},
               "slide7_discussion": {"strengthen": [{"title": "強化", "seen": "s",
                                                     "proposal": "p", "question": "q",
                                                     "icon": "planet"}],
                                     "improve": [], "band": {"title": "信頼", "tag": "弱み1位",
                                                             "seen": "s", "proposal": "p",
                                                             "question": "q", "icon": "shield"}},
               "slide8_vision": {"overall": "まとめ", "plans": [
                   {"name": "案", "seen": "s", "shift": "「前」から\\n「後」へ",
                    "change": "c", "question": "q", "icon": "flask"}],
                   "foundation": []}})
    assert "口コミ要約" in slides.slide6_voices(b)
    assert "強化すべきポイント" in slides.slide7_discussion(b)
    assert "弱み1位" in slides.slide7_discussion(b)
    assert "「前」から" in slides.slide8_vision(b)


def test_foreign_excerpt_carries_its_translation(monkeypatch):
    """日本語以外の抜粋には保存済みの和訳を併記する。日本語には付けない。"""
    from src import slides
    b = _b()
    b["voices"][1].raw_ja = "博物館は閉館していた。"
    _fake(monkeypatch, {"cards": [{"title": "t", "summary": "s", "excerpt": "",
                                   "implication": "i"}] * 2})
    s, err = ss.generate("slide6_voices", b, "KEY")
    assert not err
    assert s.data["cards"][0]["quote_ja"] == ""
    assert s.data["cards"][1]["quote_ja"] == "博物館は閉館していた。"
    html = slides._voice_cards_v2(s.data["cards"])
    assert "和訳（AI）" in html and "博物館は閉館していた。" in html
