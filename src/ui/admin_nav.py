"""管理画面のメニュー（2026-12-07 に17ページ → 3グループ＋旧画面に整理）。

サイドバーにはグループだけを出し、グループの中はページ上部のタブで切り替える。
各ページの中身（admin_mode.render の分岐）は触っていない。admin_page に
入る値も前と同じページの key なので、どこかで admin_page を直接書いても動く。

「その他（旧画面）」は、施設選択画面 → レポートの流れができる前の分析画面と
開発用の道具。普段は使わないが、消すと戻せないので畳んで残してある。
"""
from __future__ import annotations

import streamlit as st

# (グループ名, [(タブ名, ページ key), ...])
GROUPS: list[tuple[str, list[tuple[str, str]]]] = [
    ("施設と口コミ", [
        ("一覧", "dashboard"),
        ("KAIZODE から取得", "kaizode"),
        ("CSV・Excel 取り込み", "import"),
        ("施設の削除・編集", "facilities"),
    ]),
    ("レポートの準備", [
        ("事前計算", "warmup"),
        ("ページ要約", "summary"),
        ("NMSI（体験満足度）", "nmsi"),
    ]),
    ("設定", [
        ("API の使用状況", "usage"),
        ("連携設定", "integration"),
        ("アカウント", "account"),
    ]),
]
LEGACY_GROUP = "その他（旧画面）"
LEGACY: list[tuple[str, str]] = [
    ("トピックスコア", "topic"),
    ("強み・弱み", "score"),
    ("テキスト分析", "text"),
    ("レポート出力（旧）", "report"),
    ("ダミーデータ", "dummy"),
    ("CSVプロファイラ", "profiler"),
]

ALL_GROUPS = GROUPS + [(LEGACY_GROUP, LEGACY)]


def group_of(page: str) -> str:
    for name, items in ALL_GROUPS:
        if any(k == page for _, k in items):
            return name
    return GROUPS[0][0]


def items_of(group: str) -> list[tuple[str, str]]:
    for name, items in ALL_GROUPS:
        if name == group:
            return items
    return GROUPS[0][1]


def _go(page: str) -> None:
    st.session_state["admin_page"] = page


def sidebar() -> None:
    """サイドバーのグループボタン。押すとそのグループの先頭ページへ。"""
    cur = group_of(st.session_state.get("admin_page", "dashboard"))
    for name, items in GROUPS:
        st.button(name, key=f"navg_{name}", width="stretch",
                  type="primary" if cur == name else "secondary",
                  on_click=_go, args=(items[0][1],))
    with st.expander(LEGACY_GROUP, expanded=(cur == LEGACY_GROUP)):
        page = st.session_state.get("admin_page")
        for label, key in LEGACY:
            st.button(label, key=f"nav_{key}", width="stretch",
                      type="primary" if page == key else "secondary",
                      on_click=_go, args=(key,))


def tabs() -> None:
    """ページ上部の切り替え（グループに2ページ以上あるときだけ）。"""
    page = st.session_state.get("admin_page", "dashboard")
    group = group_of(page)
    items = items_of(group)
    if group == LEGACY_GROUP or len(items) < 2:
        return
    cols = st.columns(len(items))
    for col, (label, key) in zip(cols, items):
        with col:
            st.button(label, key=f"navt_{key}", width="stretch",
                      type="primary" if page == key else "secondary",
                      on_click=_go, args=(key,))
