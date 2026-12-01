"""施設名検索が、ひらがな・カタカナ・読みでも引けること（2026-12-01）。"""
from src import search

NAMES = ["多摩六都科学館", "浜松科学館 みらい～ら", "佐賀県立宇宙科学館《ゆめぎんが》",
         "掛川市屋内遊び場 mirocco（みろっこ）", "大阪府立近つ飛鳥博物館"]


def _top(q):
    got = search.search(q, NAMES, n=1)
    return got[0] if got else None


def test_katakana_and_hiragana_are_the_same():
    assert _top("ユメギンガ") == "佐賀県立宇宙科学館《ゆめぎんが》"
    assert _top("ミロッコ") == "掛川市屋内遊び場 mirocco（みろっこ）"


def test_reading_finds_kanji_names():
    assert _top("たまろくとかがくかん") == "多摩六都科学館"
    assert _top("タマロクトカガクカン") == "多摩六都科学館"
    assert _top("ちかつあすか") == "大阪府立近つ飛鳥博物館"


def test_typo_still_works():
    assert _top("多摩六都科学舘") == "多摩六都科学館"


def test_search_includes_exact_but_suggest_does_not():
    assert search.search("多摩六都科学館", NAMES, n=1) == ["多摩六都科学館"]
    assert "多摩六都科学館" not in search.suggest("多摩六都科学館", NAMES)


def test_spaces_and_symbols_are_ignored():
    assert _top("浜松科学館みらいーら") == "浜松科学館 みらい～ら"
