"""分析画面（ログイン不要）から本番DBを書き換えられないことの回帰テスト。

v0.50.0 以前、プレビュー内の PROFILE 編集パネルには認証チェックが無く、
アプリのURLを知っている人なら誰でも

    db.save_photo / db.upsert_facility / db.delete_photo

を叩けた。手動アップロードした施設写真は「規約上PPTXに載せてよい唯一の
写真」なので、消されると配布物が壊れる。

パネルは render() の深いところにあってクロージャ変数（_bundle, _prof, _fid …）
に依存するため、単体で呼び出せない。ここはソースを構文木として読み、
「書き込みが認証の内側にあること」を構造として固定する。
"""
from __future__ import annotations

import ast
from pathlib import Path

from src.ui import analysis_mode

SRC = Path(analysis_mode.__file__)
TREE = ast.parse(SRC.read_text())

WRITES = {"save_photo", "upsert_facility", "delete_photo",
          "delete_facility", "insert_reviews"}


def _write_calls(node):
    """node 以下にある db.<書き込み系>(...) の呼び出し名を集める。"""
    out = []
    for n in ast.walk(node):
        if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                and n.func.attr in WRITES
                and isinstance(n.func.value, ast.Name) and n.func.value.id == "db"):
            out.append((n.func.attr, n.lineno))
    return out


def _guards_admin(test) -> bool:
    """if 文の条件が admin_authed を見ているか。"""
    for n in ast.walk(test):
        if isinstance(n, ast.Constant) and n.value == "admin_authed":
            return True
        if isinstance(n, ast.Name) and n.id == "_can_edit":
            return True
    return False


def _render():
    for n in ast.walk(TREE):
        if isinstance(n, ast.FunctionDef) and n.name == "render":
            return n
    raise AssertionError("render() が見つからない")


def test_preview_has_no_db_writes_at_all():
    """PROFILE 編集は 2026-12-07 に外した（利用者の判断）。分析画面から
    本番DBの施設情報・写真を書き換える経路が、認証の有無に関係なく無いこと。"""
    render = _render()
    writes = [(n, ln) for n, ln in _write_calls(render)
              if n in ("save_photo", "upsert_facility", "delete_photo", "delete_facility")]
    assert not writes, writes
    assert "PROFILEを編集" not in SRC.read_text()
