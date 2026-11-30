"""変化点の月に「どの話題が増えたか」を数える。

SLIDE 4「時間軸分析」で、評価が動いた月について何が起きていたかを書くための
材料。これまで月次スコアと変化点しか要約に渡しておらず、要因に触れようと
すると口コミに無い場面を書かれてしまうので、**言及率の差だけを事実として
渡す**（2026-11-29。名古屋市科学館では手作業で集計していた処理）。

■ 何を出すか
  変化点の月の口コミと、その前後の数か月の口コミを別々に数え、
  「その語を含む口コミの割合」の差が大きい語を返す。
  件数ではなく割合で見るのは、月によって口コミ件数が3倍違うため。

■ 何を出さないか
  **原因は出さない。** 「同じ月に増えた話題」までが事実で、そこから先は
  プロンプト側で断定させない。語の並びも、増えた順に機械的に並べるだけ。
"""
from __future__ import annotations

from dataclasses import dataclass, field

# 語の採用条件。
#   少数の口コミにしか出ない語は、1〜2件のぶれで言及率が大きく動く。
MIN_HITS = 3            # 変化点の月・比較期間のどちらかでこの件数以上
MIN_DELTA_RATE = 0.05   # 言及率の差がこれ未満は誤差として捨てる
TOP_N = 6               # 返す語の数（増えた側・減った側の合計）
WINDOW = 3              # 比較に使う前後の月数（変化点の月は含めない）
MIN_MONTH_REVIEWS = 5   # 変化点の月がこれ未満なら集計しない


@dataclass
class TopicShift:
    """1語ぶんの言及率の動き。"""
    term: str
    rate: float          # 変化点の月の言及率 0〜1
    base_rate: float     # 前後の月の言及率 0〜1
    hits: int            # 変化点の月で、その語を含む口コミ件数
    base_hits: int

    @property
    def delta(self) -> float:
        return self.rate - self.base_rate

    @property
    def direction(self) -> str:
        return "増" if self.delta > 0 else "減"

    def as_facts(self) -> dict:
        """プロンプトに渡す形。**割合は % にして丸める**（生の小数を渡すと
        本文に 0.472 のような値が書かれる）。"""
        return {"語": self.term, "向き": self.direction,
                "その月の言及率": f"{self.rate * 100:.1f}%",
                "前後の月の言及率": f"{self.base_rate * 100:.1f}%",
                "その月の件数": self.hits}


@dataclass
class MonthShifts:
    ym: str
    n_reviews: int
    n_base_reviews: int
    base_months: list = field(default_factory=list)
    shifts: list = field(default_factory=list)

    def as_facts(self) -> dict:
        return {"月": self.ym, "その月の口コミ件数": self.n_reviews,
                "比較した前後の月": self.base_months,
                "比較した口コミ件数": self.n_base_reviews,
                "言及率が動いた話題": [s.as_facts() for s in self.shifts]}


def _reviews_by_month(conn, facility_id: int) -> dict:
    """{'YYYY-MM': [本文, ...]}。日本語以外も含む（言及率の分母を揃える）。"""
    rows = conn.execute(
        "SELECT strftime('%Y-%m', review_date) AS ym, "
        "COALESCE(text_ja, text) AS text FROM review "
        "WHERE facility_id = ? AND text IS NOT NULL AND text != '' "
        "AND review_date IS NOT NULL",
        (facility_id,),
    ).fetchall()
    out: dict = {}
    for r in rows:
        g = (lambda k, i: r[k] if not isinstance(r, tuple) else r[i])
        ym = g("ym", 0)
        if ym:
            out.setdefault(ym, []).append(g("text", 1))
    return out


def _doc_counts(texts: list) -> dict:
    """語 → その語を含む本文の件数。**1本文内の重複は数えない**（言及率）。"""
    from . import text_analysis  # noqa: PLC0415

    counts: dict = {}
    for t in texts:
        for term in set(text_analysis.topic_terms(t)):
            counts[term] = counts.get(term, 0) + 1
    return counts


def _neighbour_months(all_months: list, ym: str, window: int) -> list:
    """ym の前後 window か月（ym 自身は含まない）。欠けている月は飛ばす。"""
    try:
        i = all_months.index(ym)
    except ValueError:
        return []
    lo, hi = max(0, i - window), min(len(all_months), i + window + 1)
    return [m for m in all_months[lo:hi] if m != ym]


def shifts_for_month(conn, facility_id: int, ym: str, *,
                     window: int = WINDOW, top_n: int = TOP_N,
                     by_month: dict | None = None) -> MonthShifts | None:
    """ym の月と前後の月で言及率を比べる。材料が足りなければ None。"""
    by_month = by_month if by_month is not None else _reviews_by_month(
        conn, facility_id)
    here = by_month.get(ym) or []
    if len(here) < MIN_MONTH_REVIEWS:
        return None
    months = sorted(by_month)
    base_months = _neighbour_months(months, ym, window)
    base = [t for m in base_months for t in by_month[m]]
    if len(base) < MIN_MONTH_REVIEWS:
        return None

    n, nb = len(here), len(base)
    c_here, c_base = _doc_counts(here), _doc_counts(base)
    rows = []
    for term in set(c_here) | set(c_base):
        h, hb = c_here.get(term, 0), c_base.get(term, 0)
        if h < MIN_HITS and hb < MIN_HITS:
            continue
        s = TopicShift(term=term, rate=h / n, base_rate=hb / nb,
                       hits=h, base_hits=hb)
        if abs(s.delta) >= MIN_DELTA_RATE:
            rows.append(s)
    # 動きの大きい順。**増えた語だけに偏らせない**ため、絶対値で並べる。
    rows.sort(key=lambda s: abs(s.delta), reverse=True)
    return MonthShifts(ym=ym, n_reviews=n, n_base_reviews=nb,
                       base_months=base_months, shifts=rows[:top_n])


def shifts_for_change_points(conn, facility_id: int, change_points: list, *,
                             window: int = WINDOW,
                             top_n: int = TOP_N) -> dict:
    """{ym: MonthShifts}。口コミの読み込みは1回で済ませる。"""
    if not change_points:
        return {}
    by_month = _reviews_by_month(conn, facility_id)
    out = {}
    for cp in change_points:
        ym = (cp.get("ym") if isinstance(cp, dict) else getattr(cp, "ym", None))
        if not ym or ym in out:
            continue
        got = shifts_for_month(conn, facility_id, ym, window=window,
                               top_n=top_n, by_month=by_month)
        if got is not None:
            out[ym] = got
    return out
