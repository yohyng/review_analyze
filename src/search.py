"""Fuzzy facility name search.

suggest(query, names)  →  list of close matches（入力そのものは除く）
search(query, names)   →  list of matches（入力そのものも含む。施設選択画面用）

2026-12-01 に、ひらがな・カタカナと読みで引けるようにした。
  - 「ユメギンガ」で「…《ゆめぎんが》」が見つからなかった（かなの違い）
  - 「たまろくとかがくかん」で「多摩六都科学館」が見つからなかった（読み）
施設名の読みは janome（このアプリの日本語解析）で作る。KAIZODE には
施設名で探す機能が無いので、施設一覧を取ってこちらで照らし合わせる前提。
"""
from __future__ import annotations

import difflib
import re
import unicodedata
from functools import lru_cache

# 比べる前に落とす文字。空白・中黒・記号・括弧。
_DROP = re.compile(r"[\s・･\-‐―ー～〜_.,、。()（）「」『』《》【】\[\]／/]")


def _kata_to_hira(s: str) -> str:
    return "".join(chr(ord(c) - 0x60) if "ァ" <= c <= "ヶ" else c for c in s)


def _normalize(s: str) -> str:
    """全角半角・大文字小文字・かなの違い・空白と記号を吸収する。"""
    s = unicodedata.normalize("NFKC", s or "").lower()
    s = _kata_to_hira(s)
    return _DROP.sub("", s)


@lru_cache(maxsize=4096)
def reading(name: str) -> str:
    """施設名の読み（ひらがな・正規化済み）。読めない語は表記のまま。"""
    try:
        from . import text_analysis  # noqa: PLC0415
        with text_analysis._tok_lock:                 # janome は並行実行できない
            toks = list(text_analysis._tok().tokenize(name or ""))
        raw = "".join(t.reading if t.reading and t.reading != "*" else t.surface
                      for t in toks)
    except Exception:
        raw = name or ""
    return _normalize(raw)


def _score(nq: str, name: str) -> float:
    """入力と施設名の近さ 0〜1。表記と読みの高いほう。"""
    best = 0.0
    for key in (_normalize(name), reading(name)):
        if not key:
            continue
        r = difflib.SequenceMatcher(None, nq, key).ratio()
        if nq in key or key in nq:          # 一部を入れた・全部を入れた
            r = max(r, 0.75)
        best = max(best, r)
    return best


def search(query: str, names: list[str], n: int = 9,
           threshold: float = 0.45) -> list[str]:
    """近い施設名を近い順に返す（入力と同じ名前も含む）。"""
    nq = _normalize(query)
    if not nq or not names:
        return []
    scored = [(s, name) for name in names
              if (s := _score(nq, name)) >= threshold]
    scored.sort(key=lambda x: -x[0])
    return [name for _, name in scored][:n]


def suggest(query: str, names: list[str], n: int = 4) -> list[str]:
    """「これですか？」の候補。入力そのものと同じ名前は出さない。"""
    nq = _normalize(query)
    return [name for name in search(query, names, n=n + 1)
            if _normalize(name) != nq][:n]
