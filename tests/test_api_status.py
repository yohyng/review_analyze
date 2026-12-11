"""API の使用状況（api_status）：仕様に対しての判定と、帳簿へのトークン記録。"""
from datetime import datetime, timezone

from src import api_status as a
from src import db, kaizode, llm, places_usage
from src.ui import components

MID = datetime(2026, 12, 16, 3, 0, tzinfo=timezone.utc)   # 月の半ばすぎ


def test_kaizode_ok_and_projection():
    s = a.kaizode_status(266_719, 600_000, MID)
    assert s.level == a.OK
    assert s.headline == "266,719 / 600,000 件"
    assert any("残り 333,281 件" in x for x in s.lines)
    assert any("月末" in x for x in s.lines)
    assert any("1月1日にリセット" in x for x in s.lines)


def test_kaizode_projection_over_is_warn():
    s = a.kaizode_status(400_000, 600_000, MID)     # ペースだと月末 約80万
    assert s.level == a.WARN
    assert any("上限を超える" in x for x in s.lines)


def test_kaizode_over():
    assert a.kaizode_status(600_000, 600_000, MID).level == a.OVER


def test_no_projection_early_in_month():
    early = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
    s = a.kaizode_status(500_000, 600_000, early)
    assert not any("月末" in x for x in s.lines)


def test_gemini_without_limit_and_429():
    day = "2026-12-15"            # MID は UTC 3時 → 太平洋時間ではまだ前日
    s = a.gemini_status({f"gemini@{day}": 12, "gemini": 40}, "free", 0, MID)
    assert s.level == a.OK and s.pct is None
    assert "未設定" in " ".join(s.lines)
    s = a.gemini_status({f"gemini@{day}": 12, f"gemini_429@{day}": 2}, "free", 0, MID)
    assert s.level == a.OVER


def test_gemini_rpd_and_cost():
    day = "2026-12-15"
    u = {f"gemini@{day}": 230, "gemini_tok_in": 1_000_000, "gemini_tok_out": 1_000_000}
    s = a.gemini_status(u, "free", 250, MID)
    assert s.level == a.WARN and s.headline == "今日 230 / 250 回"
    assert "請求なし" in s.lines[-1] and "有料なら約420円" in s.lines[-1]
    s = a.gemini_status(u, "paid", 250, MID)
    assert "約420円" in s.lines[-1] and "請求なし" not in s.lines[-1]


def test_places_worst_sku_and_cost():
    s = a.places_status({"search_full": 1500, "photo": 100, "search_id": 9999}, MID)
    assert s.level == a.OVER
    assert s.headline == "1,500 / 1,000 回"
    # 500回超過 × $35/1000 × 150円 = 2,625円
    assert any("約2,625円" in x for x in s.lines)


def test_places_empty_is_ok():
    s = a.places_status({}, MID)
    assert s.level == a.OK


def test_collect_and_settings_roundtrip(tmp_path):
    conn = db.get_conn(str(tmp_path / "t.db"))
    db.init_db(conn)
    assert a.read_settings(conn) == ("free", 0)
    db.set_setting(conn, a.SET_GEMINI_PLAN, "paid")
    db.set_setting(conn, a.SET_GEMINI_RPD, 1000)
    assert a.read_settings(conn) == ("paid", 1000)
    kaizode.set_monthly_limit(conn, 600_000)
    out = a.collect(conn)
    assert [s.service.split("（")[0] for s in out] == ["KAIZODE", "Gemini", "Google Places"]
    html = components.api_status_cards_html(out)
    assert html.count("border-radius:14px") == 3


class _Resp:
    status_code = 200

    def json(self):
        return {"usageMetadata": {"promptTokenCount": 120, "candidatesTokenCount": 80,
                                  "thoughtsTokenCount": 5}}


def test_tokens_recorded(tmp_path):
    conn = db.get_conn(str(tmp_path / "t.db"))
    db.init_db(conn)
    places_usage.install(conn)
    try:
        llm._record_tokens(_Resp())
        llm._record_tokens(_Resp())
        u = places_usage.usage(conn)
        assert u["gemini_tok_in"] == 240 and u["gemini_tok_out"] == 170
        assert not any(k.startswith("gemini_tok_in@") for k in u)
    finally:
        llm.set_recorder(None)
