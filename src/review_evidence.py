"""施設全体の「口コミから測れる事実」をひとまとめにする。

要約を書かせるページの材料。これまで各ページには指標スコアしか渡しておらず、
8枚目の未来像のように具体を要する文章が書けなかった（代表口コミは4象限の
1件ずつしか無かった）。

■ なぜ原文をまとめて渡さないか
  口コミ50件で約1万文字。6ページぶん渡すと入力だけで膨らむうえ、
  **渡した原文のどこを根拠にしたかが後から検証できない。**
  言及率と抜粋なら、生成文に出た語が本当に上位にあるか、引用が本当に
  存在するかを機械で照合できる（voices.apply_llm_result と同じ考え方）。

■ 何を出すか
  1. 言及率上位の語（その語を含む口コミの割合）
  2. 語ごとの平均★（「話題だが評価は低い」が見える）
  3. 語ごとの短い抜粋（**原文そのまま**。切る以外の加工はしない）

■ 何を出さないか
  **原因と解釈は出さない。** 語・割合・平均★・原文までが事実。
"""
from __future__ import annotations

from dataclasses import dataclass, field

TOP_TERMS = 20          # 渡す語の数
EXCERPTS_PER_TERM = 2   # 語ごとの抜粋件数
EXCERPT_CHARS = 90      # 抜粋の長さ。文の切れ目があればそこで切る
MIN_HITS = 5            # この件数未満の語は渡さない（1〜2件のぶれを拾わない）

# 抜粋に出さない言語。訳す中身が無いものだけを外す。
#   日本語以外の本文は translate.py が text_ja に和訳を入れるので、
#   **言語で除外しない。** 訳が無ければ原文をそのまま引く。
#   除外すると「対象にしない」ことになる（2026-11-30 に方針変更）。
_SKIP_LANGS = ("symbols", "empty")


@dataclass
class TermFact:
    """1語ぶんの事実。"""
    term: str
    hits: int
    total: int
    rating_mean: float | None = None
    excerpts: list = field(default_factory=list)

    @property
    def rate(self) -> float:
        return self.hits / self.total if self.total else 0.0

    def as_facts(self) -> dict:
        out: dict = {"語": self.term,
                     "言及率": f"{self.rate * 100:.1f}%",
                     "件数": self.hits}
        if self.rating_mean is not None:
            out["その語を含む口コミの平均★"] = round(self.rating_mean, 2)
        if self.excerpts:
            out["抜粋"] = list(self.excerpts)
        return out


@dataclass
class Evidence:
    total: int = 0
    rating_mean: float | None = None
    terms: list = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.terms)

    def as_facts(self) -> dict:
        out: dict = {"対象にした口コミ件数": self.total,
                     "話題": [t.as_facts() for t in self.terms]}
        if self.rating_mean is not None:
            out["全体の平均★"] = round(self.rating_mean, 2)
        return out

    def term_set(self) -> set:
        """渡した語。生成文の照合に使う。"""
        return {t.term for t in self.terms}

    def excerpt_set(self) -> set:
        """渡した抜粋。生成文の照合に使う。"""
        return {e for t in self.terms for e in t.excerpts}


def clip(text: str, limit: int = EXCERPT_CHARS) -> str:
    """原文を短く切る。**言い換えない。**

    句点があればそこで切り、無ければ長さで切って「…」を付ける。
    """
    t = " ".join((text or "").split())
    if len(t) <= limit:
        return t
    head = t[:limit]
    for sep in ("。", "！", "？", "、"):
        i = head.rfind(sep)
        if i >= limit // 2:
            return head[:i + 1]
    return head + "…"


def _rows(conn, facility_name: str) -> list:
    rows = conn.execute(
        "SELECT r.rating, COALESCE(r.text_ja, r.text) AS body, r.text_lang "
        "FROM review r JOIN facility f ON f.id = r.facility_id "
        "WHERE f.name = ? AND r.text IS NOT NULL AND r.text != ''",
        (facility_name,),
    ).fetchall()
    out = []
    for r in rows:
        g = (lambda k, i: r[k] if not isinstance(r, tuple) else r[i])
        out.append((g("rating", 0), g("body", 1), g("text_lang", 2) or ""))
    return out


def build(conn, facility_name: str, *, top: int = TOP_TERMS,
          per_term: int = EXCERPTS_PER_TERM,
          min_hits: int = MIN_HITS) -> Evidence:
    """施設全体の言及率・平均★・抜粋を集める。失敗しても例外は出さない。"""
    from . import reliability, text_analysis  # noqa: PLC0415

    rows = _rows(conn, facility_name)
    if not rows:
        return Evidence()

    total = len(rows)
    rated = [float(r) for r, _, _ in rows if r is not None]
    overall = sum(rated) / len(rated) if rated else None

    # 語 → [(rating, text), ...]。1本文内の重複は数えない（言及率）。
    hits: dict = {}
    for rating, text, lang in rows:
        for term in set(text_analysis.topic_terms(text)):
            hits.setdefault(term, []).append((rating, text, lang))

    ranked = sorted(hits.items(), key=lambda kv: -len(kv[1]))
    terms = []
    # 同じ口コミを何語ぶんも引かない。長い口コミは上位語をいくつも含むので、
    # 素直に選ぶと同じ本文が5語ぶん並び、材料が実際より薄く見える。
    used: set = set()
    for term, got in ranked:
        if len(got) < min_hits:
            break                 # 件数の降順なので、ここから先は全部少ない
        if len(terms) >= top:
            break
        vals = [float(r) for r, _, _ in got if r is not None]
        # 抜粋は「切らずに済む範囲でいちばん中身のあるもの」を選ぶ。
        #   短い順にすると「良い場所」「大人でも楽しめます。」のような、
        #   読んでも何も分からない断片ばかりになる（2026-11-29）。
        #   上限以内のものは長い順、上限を超えるものは短い順（切る量が
        #   少ない順）で、その後ろに回す。
        quotable = [t for _, t, lang in got
                    if (lang or reliability.language_of(t)) not in _SKIP_LANGS]
        lim = EXCERPT_CHARS
        quotable.sort(key=lambda t: (len(t) > lim,
                                     len(t) if len(t) > lim else -len(t)))
        # 未使用を優先するが、**使い切ったら使い回す。** 絶対に重複を
        # 許さないと、口コミの種類が少ない施設で後ろの語の抜粋が
        # 全部空になる（同じ本文が複数の語に該当するため）。
        cand: list = []
        for t in quotable:               # 同じ語の中では重複させない
            c = clip(t)
            if c not in cand:
                cand.append(c)
        fresh = [c for c in cand if c not in used]
        picked = (fresh + [c for c in cand if c in used])[:per_term]
        used.update(picked)
        terms.append(TermFact(
            term=term, hits=len(got), total=total,
            rating_mean=(sum(vals) / len(vals)) if vals else None,
            excerpts=picked))
    return Evidence(total=total, rating_mean=overall, terms=terms)


def unknown_terms(text: str, ev: Evidence) -> list:
    """生成文に出た「」内の語のうち、渡していない語を返す。

    検証用。渡していない語が出ていれば、口コミに無い話題を書いている。
    **指標名は「」で囲ませているので、指標名の集合を除いて使う。**
    """
    import re  # noqa: PLC0415

    known = ev.term_set()
    out = []
    for m in re.findall(r"[「『]([^」』]{1,24})[」』]", text or ""):
        if m not in known and m not in out:
            out.append(m)
    return out
