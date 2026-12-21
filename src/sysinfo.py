"""プロセスのメモリ使用量（サーバが落ちた理由の切り分け用。2026-12-21）。

Streamlit Community Cloud はメモリの上限を超えるとアプリを再起動する。
そのとき画面には「サーバからの更新が止まっています」しか出ず、理由が分からない。
工程ごとのメモリを画面とログ（Manage app → ログ）に残して、落ちた直前の値を見られるようにする。
"""
from __future__ import annotations


def rss_mb() -> float | None:
    """いまの常駐メモリ（MB）。読めなければ None。"""
    try:
        with open("/proc/self/status", encoding="ascii") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024
    except Exception:
        pass
    try:
        import resource  # noqa: PLC0415
        import sys  # noqa: PLC0415
        r = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return r / (1024 * 1024) if sys.platform == "darwin" else r / 1024
    except Exception:
        return None
