"""Cached data-access layer for the VoiceBAUM UI.

Wraps the single DB connection (one cached resource) and the heavier
per-facility queries / computations behind @st.cache_data so Streamlit reruns
stay cheap. Every helper fetches the shared connection via get_conn().
"""
from __future__ import annotations

import io

import streamlit as st

from src import analysis, db, review_csv, topic_score


@st.cache_resource
def get_conn():
    """The single app-wide DB connection (Turso or local SQLite), initialised."""
    c = db.get_conn()
    db.init_db(c)
    return c


@st.cache_data(ttl=30, show_spinner=False)
def all_facility_names() -> list[str]:
    """施設名一覧（30秒TTLキャッシュ）。登録直後は _clear_list_cache() で即時無効化。"""
    return analysis.facility_names(get_conn())


@st.cache_data(ttl=30, show_spinner=False)
def review_counts() -> dict[str, int]:
    """name -> review count (30秒TTL)。"""
    rows = get_conn().execute(
        """SELECT f.name, COUNT(r.id) FROM facility f
           LEFT JOIN review r ON r.facility_id = f.id
           GROUP BY f.id""",
    ).fetchall()
    return {r[0]: r[1] for r in rows}


@st.cache_data(ttl=30, show_spinner=False)
def facility_meta() -> dict[str, str]:
    """name -> sub-line (category, else review count) for the search dropdown（30秒TTL）。"""
    rows = get_conn().execute(
        """SELECT f.name, f.category, COUNT(r.id) FROM facility f
           LEFT JOIN review r ON r.facility_id = f.id GROUP BY f.id""",
    ).fetchall()
    out = {}
    for name, cat, cnt in rows:
        out[name] = cat if cat else (f"口コミ {cnt}件" if cnt else "口コミ未登録")
    return out


@st.cache_data(ttl=30, show_spinner=False)
def topic_sig() -> tuple:
    """Data signature for topic-matrix cache invalidation（30秒TTL）。"""
    rows = get_conn().execute(
        """SELECT f.name, COUNT(r.id) FROM facility f
           LEFT JOIN review r ON r.facility_id = f.id GROUP BY f.id""",
    ).fetchall()
    return tuple(sorted((r[0], r[1]) for r in rows))


# 施設単位の集計は、書き込みのたびに clear_list_caches() で明示的に消している
# （KAIZODE 取り込み・CSV 取り込み・施設削除・NMSI 実行）。期限は「別の
# プロセスが書いた」場合（GitHub Actions の日次同期）の追従用なので長めに取る。
# 30秒だと、操作の間が少し空くたびに4〜7問い合わせが戻ってくる（実測）。
STATS_TTL = 600


@st.cache_data(ttl=STATS_TTL, show_spinner=False)
def facility_stats(name: str):
    """施設カード・設定画面用の集計（STATS_TTL）。

    **画面描画のたびに呼ばれる**（設定画面で何か押すたび）。素で呼ぶと
    1回あたり4問い合わせになり、Turso では1問い合わせ＝1往復なので
    ボタンを押すたびに遅れる（2026-11-26 実測: 設定画面の再描画1回で
    7問い合わせ、そのうち4つがこれ）。

    取り込み直後に件数を確かめる箇所（_kz_pull）は、キャッシュを
    消してから呼ぶか、db.facility_stats を直接使うこと。
    """
    return db.facility_stats(get_conn(), name)


@st.cache_data(ttl=STATS_TTL, show_spinner=False)
def has_nmsi(name: str) -> bool:
    """NMSI の結果が保存済みか（レポート枚数の表示用。STATS_TTL）。

    結果そのものは要らないので bool だけ返す。素で呼ぶと再描画のたびに
    2問い合わせ走っていた。
    """
    try:
        from src.nmsi import run as _nmsi_run  # noqa: PLC0415
        return bool(_nmsi_run.get_result(get_conn(), name))
    except Exception:
        return False


@st.cache_data(ttl=STATS_TTL, show_spinner=False)
def picker_cards():
    """施設選択画面のカード材料（口コミ・平均★・期間）を全施設ぶん（STATS_TTL）。

    画面で何か押すたびに再描画されるので、素で呼ぶと押すたびに全口コミの
    集計が1往復走る。取り込み・削除のたびに clear_list_caches() で消える。
    """
    from src import facility_picker  # noqa: PLC0415
    return facility_picker.load_cards(get_conn())


@st.cache_data(ttl=STATS_TTL, show_spinner=False)
def facility_overview():
    """管理画面の施設一覧（STATS_TTL）。取り込み・削除で clear_list_caches() が消す。"""
    return db.facility_overview(get_conn())


@st.cache_data(ttl=60, show_spinner=False)
def warmup_status():
    """事前計算のページの数字（言語判定待ち・訳待ち件数と文字数・未計算の施設）。

    どれも口コミ全件を数える問い合わせで、ページを開くたびに4回走っていた。
    1分覚える（事前計算のボタンを押したら clear_list_caches で消す）。
    """
    from src import translate, warmup  # noqa: PLC0415
    c = get_conn()
    unmarked = c.execute("SELECT COUNT(*) FROM review WHERE text_lang IS NULL").fetchone()[0]
    n, chars = translate.pending_stats(c)
    todo, n_fac = warmup.survey(c)
    return unmarked, n, chars, todo, n_fac


def clear_list_caches() -> None:
    """施設を追加/削除した直後に呼んでリスト系キャッシュを即時無効化。"""
    all_facility_names.clear()
    review_counts.clear()
    facility_meta.clear()
    topic_sig.clear()
    facility_stats.clear()
    has_nmsi.clear()
    picker_cards.clear()
    facility_overview.clear()
    warmup_status.clear()


@st.cache_data(show_spinner=False)
def topic_matrix_cached(sig):
    """{facility: TopicScoreResult} for all facilities (heavy → cached by data sig)."""
    conn = get_conn()
    names = analysis.facility_names(conn)
    return topic_score.facility_topic_matrix(conn, names)


@st.cache_data(show_spinner=False)
def photo_from_db(fid: int, sig):
    """(bytes, mime) or None — cached BLOB fetch (sig=updated_at invalidates)."""
    d = db.get_photo(get_conn(), fid)
    return (d["image"], d["mime"]) if d else None


@st.cache_data(show_spinner=False)
def infer_facilities_cached(file_bytes: bytes):
    """施設推定はファイル全体を再解析するため重い。チェック操作のたびに走ると
    大きなCSVでプロセスが落ちる → ファイル内容でキャッシュ（返り値は小さいサマリ）。"""
    return review_csv.infer_facilities(io.BytesIO(file_bytes))


@st.cache_data(show_spinner=False, max_entries=8)
def parse_reviews_cached(file_bytes: bytes, facility_key):
    """単一施設プレビューの再解析（テキスト入力の再実行ごと）を防ぐためキャッシュ。
    max_entries でメモリを抑制。複数施設の保存ループでは使わない（1件ずつ処理）。"""
    return review_csv.parse_reviews(io.BytesIO(file_bytes), facility_key=facility_key)
