"""外部 API（KAIZODE・Gemini・Google Places）の使用状況を、各サービスの仕様と並べる。

どのサービスも「今あといくつ使えるか」を安く聞く口が無い（2026-12-11 時点）。
そこで**このアプリが数えた回数**と、**分かっている上限・無料枠・単価**を並べて、
「今どこにいるか」「このペースだと月末どうなるか」を出す。

仕様の数字はコードに固定せず、ここに集める（変わったらここだけ直す）。
Gemini の1日の上限は契約（無料枠／有料）とモデルと時期で変わり、公式の数字も
よく変わるので、管理画面で AI Studio の値を入れてもらう（既定は未設定）。

DB の問い合わせは3回（KAIZODE の帳簿・API の帳簿・設定）。ダッシュボードで毎回呼ぶため。
"""
from __future__ import annotations

import calendar
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional

# ── 仕様（2026-12-11 に確認。各サービスの料金表が正） ─────────────────────────
JPY_PER_USD = 150

# Google Places（2025年3月からの SKU ごとの月の無料枠と、超えたあとの最初の単価）
#   kind: (月の無料回数, 1,000回あたりの USD, 説明)。無料回数 None は無制限。
PLACES_SPEC = {
    "search_id": (None, 0.0, "IDだけの検索（Essentials）。無料・無制限"),
    "search_basic": (5000, 32.0, "名前・住所つき検索（Pro）"),
    "search_full": (1000, 35.0, "口コミ数・★つき検索（Enterprise）"),
    "details": (1000, 20.0, "施設の詳細（Enterprise）"),
    "photo": (1000, 7.0, "写真（Place Details Photos）"),
}

# Gemini（gemini-2.5-flash の有料枠の単価。translate.py の見込みと同じ値）
GEMINI_IN_PER_M = 0.30
GEMINI_OUT_PER_M = 2.50

# 設定のキー（app_setting）
SET_GEMINI_PLAN = "gemini_plan"          # "free" / "paid"
SET_GEMINI_RPD = "gemini_rpd_limit"      # 1日の呼び出し上限（AI Studio の値）。0=未設定

OK, WARN, OVER = "ok", "warn", "over"
STATUS_LABEL = {OK: "余裕あり", WARN: "注意", OVER: "上限に到達"}


@dataclass
class Status:
    service: str
    level: str = OK
    headline: str = ""                  # 主な数字（例：266,719 / 600,000 件）
    pct: Optional[float] = None         # 主な上限に対する割合（0〜1）。上限なしは None
    lines: list[str] = field(default_factory=list)   # 補足（残り・月末見込み・リセット）
    note: str = ""                      # 数字の出どころ

    @property
    def label(self) -> str:
        return STATUS_LABEL[self.level]


def _level(pct: Optional[float], projected_over: bool = False) -> str:
    if pct is None:
        return WARN if projected_over else OK
    if pct >= 1.0:
        return OVER
    if pct >= 0.8 or projected_over:
        return WARN
    return OK


def month_progress(now: datetime) -> tuple[float, int, datetime]:
    """(月の経過割合, 月の日数, 次の月初)。経過は日単位でなく時刻まで見る。"""
    days = calendar.monthrange(now.year, now.month)[1]
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    nxt = (start + timedelta(days=days))
    frac = (now - start).total_seconds() / (days * 86400)
    return max(frac, 1e-6), days, nxt


def project(used: int, frac: float) -> Optional[int]:
    """今のペースで月末まで使ったときの見込み。月初の数時間は当てにならないので出さない。"""
    if frac < 0.1 or used <= 0:        # 3日目くらいまでは出さない
        return None
    return int(round(used / frac))


def _yen(usd: float) -> str:
    return f"約{usd * JPY_PER_USD:,.0f}円"


# ── 各サービス ──────────────────────────────────────────────────────────────

def kaizode_status(used: int, limit: int, now: datetime) -> Status:
    frac, _days, nxt = month_progress(now)
    st = Status("KAIZODE（口コミの取得）")
    st.note = "取り込んだ口コミの件数。KAIZODE の画面の数字と合わせられます"
    if limit <= 0:
        st.headline = f"{used:,} 件"
        st.lines.append("上限：未設定")
        return st
    st.pct = used / limit
    proj = project(used, frac)
    over = proj is not None and proj > limit
    st.level = _level(st.pct, over)
    st.headline = f"{used:,} / {limit:,} 件"
    st.lines.append(f"残り {max(limit - used, 0):,} 件")
    if proj is not None:
        st.lines.append(f"このペースだと月末 約{proj:,} 件"
                        + ("（上限を超える）" if over else ""))
    st.lines.append(f"{nxt.month}月1日にリセット")
    return st


def gemini_status(usage: dict, plan: str, rpd: int, now: datetime) -> Status:
    """usage は places_usage の今月ぶん（gemini / gemini@日付 / gemini_429@日付 / gemini_tok_*）。"""
    day = (now - timedelta(hours=8)).strftime("%Y-%m-%d")    # 太平洋時間の0時で日が変わる
    today = int(usage.get(f"gemini@{day}", 0))
    hit = int(usage.get(f"gemini_429@{day}", 0))
    month_calls = int(usage.get("gemini", 0))
    tin = int(usage.get("gemini_tok_in", 0))
    tout = int(usage.get("gemini_tok_out", 0))
    usd = tin / 1e6 * GEMINI_IN_PER_M + tout / 1e6 * GEMINI_OUT_PER_M
    free = plan != "paid"

    st = Status("Gemini（和訳・文章の生成）")
    st.note = "このアプリが呼んだ回数。1日の上限は AI Studio の「レート制限」が正"
    if rpd > 0:
        st.pct = today / rpd
        st.headline = f"今日 {today:,} / {rpd:,} 回"
        st.lines.append(f"今日の残り {max(rpd - today, 0):,} 回")
    else:
        st.headline = f"今日 {today:,} 回"
        st.lines.append("1日の上限：未設定（「詳しく・上限を設定」で入れられます）")
    st.level = _level(st.pct)
    if hit:
        st.level = OVER
        st.lines.append(f"今日 {hit:,} 回 上限に当たった（429）")
    st.lines.append("日本時間 17時ごろリセット（太平洋時間の0時）")
    plan_txt = "無料枠" if free else "有料"
    cost = ("請求なし" if free else _yen(usd)) if (tin or tout) else "—"
    ref = f"（有料なら{_yen(usd)}）" if free and (tin or tout) else ""
    st.lines.append(f"今月 {month_calls:,} 回・{plan_txt}・{cost}{ref}")
    return st


def places_status(usage: dict, now: datetime) -> Status:
    frac, _days, nxt = month_progress(now)
    st = Status("Google Places（施設検索・写真）")
    st.note = "このアプリが呼んだ回数。無料枠は種類ごとに月単位"
    worst_pct, worst_kind, usd, proj_over = 0.0, "", 0.0, False
    for kind, (cap, per_k, _desc) in PLACES_SPEC.items():
        n = int(usage.get(kind, 0))
        if cap is None:
            continue
        pct = n / cap
        if pct >= worst_pct:
            worst_pct, worst_kind = pct, kind
        usd += max(n - cap, 0) / 1000 * per_k
        p = project(n, frac)
        if p is not None and p > cap:
            proj_over = True
    total = sum(int(usage.get(k, 0)) for k in PLACES_SPEC)
    st.pct = worst_pct
    st.level = _level(worst_pct, proj_over)
    cap = PLACES_SPEC[worst_kind][0] if worst_kind else 0
    used = int(usage.get(worst_kind, 0)) if worst_kind else 0
    desc = PLACES_SPEC[worst_kind][2] if worst_kind else ""
    st.headline = f"{used:,} / {cap:,} 回" if worst_kind else f"{total:,} 回"
    st.lines.append(f"いちばん使っている枠：{desc}")
    st.lines.append(f"今月の合計 {total:,} 回・無料枠を超えた分 "
                    + (_yen(usd) if usd else "0円"))
    if proj_over:
        st.lines.append("このペースだと月末に無料枠を超える種類がある")
    st.lines.append(f"{nxt.month}月1日にリセット（太平洋時間）")
    return st


# ── まとめて読む ────────────────────────────────────────────────────────────

def read_settings(conn) -> tuple[str, int]:
    try:
        rows = conn.execute(
            "SELECT key, value FROM app_setting WHERE key IN (?, ?)",
            (SET_GEMINI_PLAN, SET_GEMINI_RPD)).fetchall()
    except Exception:
        rows = []
    d = {r[0]: r[1] for r in rows}
    plan = d.get(SET_GEMINI_PLAN) or "free"
    try:
        rpd = int(str(d.get(SET_GEMINI_RPD) or 0).strip())
    except ValueError:
        rpd = 0
    return plan, max(rpd, 0)


def collect(conn, now: Optional[datetime] = None) -> list[Status]:
    """3サービスぶんの Status。読めないものは「読めませんでした」の Status にする。"""
    from . import kaizode, places_usage  # noqa: PLC0415

    now = now or datetime.now(timezone.utc)
    out: list[Status] = []
    try:
        out.append(kaizode_status(kaizode.get_monthly_usage(conn),
                                  kaizode.monthly_limit(conn), now))
    except Exception as e:  # noqa: BLE001
        out.append(Status("KAIZODE（口コミの取得）", WARN, "—", lines=[f"読めませんでした：{e}"]))
    usage = places_usage.usage(conn)
    plan, rpd = read_settings(conn)
    out.append(gemini_status(usage, plan, rpd, now))
    out.append(places_status(usage, now))
    return out
