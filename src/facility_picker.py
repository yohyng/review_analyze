"""施設選択画面（1 分析する施設 → 2 比べる施設 → フッターで実行）の材料。

Streamlit に依存しない部分だけをここに置く。画面は src/ui/setup_screen.py。
カードに出す「口コミ・平均★・期間」を全施設ぶん1回の問い合わせで取るのは、
Turso では1問い合わせ＝1往復で、施設ごとに db.facility_stats を呼ぶと
カードの数だけ待たされるため。
"""
from __future__ import annotations

import csv
import io
from dataclasses import dataclass

from src import search

# 何も入れていないときに出すサンプル。種類がばらけるように選んである
# （科学館／企業ミュージアム／屋内遊び場／歴史博物館／美術館／文学館）。
# DB の正式名と表記が揺れても当たるよう、名前の一部で探す。
SAMPLE_HINTS = (
    "多摩六都科学館", "ニンテンドーミュージアム", "mirocco",
    "長崎歴史文化博物館", "かわら美術館", "魔法の文学館",
)
N_TARGET_SAMPLES = 3      # 1 分析する施設
N_PEER_SAMPLES = 6        # 2 比べる施設（選んだぶんだけ減る）
MAX_PEERS = 5


@dataclass(frozen=True)
class Card:
    name: str
    count: int
    rating: float | None
    oldest: str | None
    newest: str | None
    category: str = ""

    @property
    def collected(self) -> bool:
        return self.count > 0

    @property
    def count_label(self) -> str:
        return f"{self.count:,}" if self.count else "—"

    @property
    def rating_label(self) -> str:
        return f"{self.rating:.1f}" if self.rating else "—"

    @property
    def period_label(self) -> str:
        return period_label(self.oldest, self.newest)


def period_label(oldest: str | None, newest: str | None) -> str:
    """'2023/11〜2026/11'。日付が無ければ '—'。"""
    def ym(s):
        s = (s or "").strip()
        return f"{s[:4]}/{s[5:7]}" if len(s) >= 7 and s[4] in "-/" else ""
    a, b = ym(oldest), ym(newest)
    if not a and not b:
        return "—"
    return f"{a or b}〜{b or a}"


def load_cards(conn) -> dict[str, Card]:
    """全施設のカード材料を1回の問い合わせで取る。"""
    rows = conn.execute(
        """SELECT f.name, COALESCE(f.category, ''), COUNT(r.id),
                  AVG(CAST(r.rating AS REAL)), MIN(r.review_date), MAX(r.review_date)
           FROM facility f LEFT JOIN review r ON r.facility_id = f.id
           GROUP BY f.id"""
    ).fetchall()
    return {r[0]: Card(name=r[0], category=r[1] or "", count=int(r[2] or 0),
                       rating=(float(r[3]) if r[3] is not None else None),
                       oldest=r[4], newest=r[5])
            for r in rows}


def samples(cards: dict[str, Card], n: int, exclude=()) -> list[str]:
    """サンプルの施設名。SAMPLE_HINTS に当たるものを先に、足りなければ
    口コミの多い順に、まだ出していない種類の施設で埋める。

    exclude（選んだ施設）は除くだけで**埋め直さない**。2 のサンプルは
    選ぶたびに 6→5→… と減っていく見せ方にしている。
    """
    ex = set(exclude)
    pool = [c for c in cards.values() if c.collected]
    picked: list[str] = []
    for hint in SAMPLE_HINTS:
        h = search._normalize(hint)
        for c in sorted(pool, key=lambda c: -c.count):
            if c.name not in picked and h and h in search._normalize(c.name):
                picked.append(c.name)
                break
    if len(picked) < n:
        seen = {cards[p].category for p in picked}
        for c in sorted(pool, key=lambda c: -c.count):
            if len(picked) >= n:
                break
            if c.name in picked:
                continue
            if c.category and c.category in seen:
                continue
            picked.append(c.name)
            seen.add(c.category)
        for c in sorted(pool, key=lambda c: -c.count):
            if len(picked) >= n:
                break
            if c.name not in picked:
                picked.append(c.name)
    return [p for p in picked[:n] if p not in ex]


def find(cards: dict[str, Card], query: str, exclude=(), n: int = 8) -> list[str]:
    """ひらがな・カタカナ・読みでも当たる施設名検索（src/search.py）。"""
    ex = set(exclude)
    names = [c for c in cards if c not in ex]
    return search.search(query, names, n=n)


def summary(cards: dict[str, Card], target: str | None, peers: list[str]) -> dict:
    """フッターの集計。"""
    chosen = ([target] if target else []) + list(peers)
    known = [cards[c] for c in chosen if c in cards]
    return {
        "facilities": len(chosen),
        "reviews": sum(c.count for c in known),
        "uncollected": [c.name for c in known if not c.collected],
    }


# 書き出す列。投稿者名と URL は**取り込んでいない**ので出しようがないが、
# reviewer_name 列は DB に残っている古いデータがあり得るので明示的に選ばない。
CSV_COLUMNS = ("施設名", "投稿日", "評価", "言語", "本文", "和訳", "施設からの返信")


def reviews_csv(conn, names: list[str]) -> bytes:
    """選んだ施設の口コミを CSV（Excel で開ける UTF-8 BOM 付き）で返す。"""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(CSV_COLUMNS)
    for name in names:
        rows = conn.execute(
            """SELECT f.name, r.review_date, r.rating, r.text_lang, r.text,
                      r.text_ja, r.owner_response
               FROM review r JOIN facility f ON f.id = r.facility_id
               WHERE f.name = ? ORDER BY r.review_date DESC""",
            (name,),
        ).fetchall()
        for r in rows:
            w.writerow(["" if v is None else v for v in r])
    return ("﻿" + buf.getvalue()).encode("utf-8")


# ── 口コミ未取得の候補（KAIZODE の発注済み・Google マップ）─────────────── #
#   2026-12-09：「福井」と入れても DB にある1件しか出なかった。DB に無い施設は
#   KAIZODE のデータセット一覧（無料）と Google Places の検索から候補を出す。

@dataclass(frozen=True)
class External:
    name: str
    source: str                     # "kaizode"（発注済み）/ "google"（新規）
    review_count: int | None = None  # Google の総口コミ数 or KAIZODE の保存件数
    rating: float | None = None
    address: str = ""
    place_id: str = ""
    maps_url: str = ""

    @property
    def count_label(self) -> str:
        return f"約{self.review_count:,}" if self.review_count else "—"

    @property
    def rating_label(self) -> str:
        return f"{self.rating:.1f}" if self.rating else "—"

    @property
    def area(self) -> str:
        """住所から都道府県＋市区町村だけ（同名の別施設を見分ける最小限）。"""
        import re as _re
        a = _re.sub(r"^日本、?\s*", "", self.address or "")
        a = _re.sub(r"^〒?\d{3}-?\d{4}\s*", "", a)
        m = _re.match(r"(.+?[都道府県])(.+?[市区町村郡])", a)
        return (m.group(1) + m.group(2)) if m else a[:12]


# 地名だけ（「福井」「名古屋」）で探したときは、駅や市役所ではなく施設が
# 出るように言葉を足す。施設を表す語が入っていればそのまま。
_FACILITY_WORDS = ("館", "園", "パーク", "ミュージアム", "センター", "施設", "モール",
                   "ランド", "ワールド", "ホール", "劇場", "城", "寺", "神社", "公園",
                   "museum", "park", "zoo")


def google_query(q: str) -> str:
    q = " ".join((q or "").split())
    if any(w in q.lower() for w in _FACILITY_WORDS):
        return q
    return f"{q} 観光 施設"


def external_candidates(query: str, cards: dict, datasets: list, google: list,
                        exclude=(), n: int = 9) -> list[External]:
    """DB に無い候補を、KAIZODE（発注済み）→ Google（新規）の順に返す。

    datasets: KAIZODE の list_datasets() の要素。google: places.Candidate を
    dict にしたもの。DB にある施設・同じ名前の重複は除く。
    """
    from . import kaizode  # noqa: PLC0415

    known = {search._normalize(n) for n in list(cards) + list(exclude)}
    out: list[External] = []
    seen: set[str] = set(known)

    kz_names = {(d.get("dataset_name") or "").strip(): d for d in datasets or []}
    for nm in search.search(query, [k for k in kz_names if k], n=n):
        key = search._normalize(nm)
        if key in seen:
            continue
        seen.add(key)
        out.append(External(name=nm, source="kaizode",
                            review_count=kaizode.saved_count(kz_names[nm])))

    for g in google or []:
        nm = (g.get("name") or "").strip()
        key = search._normalize(nm)
        if not nm or key in seen or any(key in s or s in key for s in seen if len(s) >= 4):
            continue
        seen.add(key)
        out.append(External(name=nm, source="google", review_count=g.get("review_count"),
                            rating=g.get("rating"), address=g.get("address") or "",
                            place_id=g.get("place_id") or "",
                            maps_url=g.get("maps_uri") or g.get("maps_url") or ""))
    return out[:n]
