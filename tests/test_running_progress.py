"""分析中の画面：止まったら止まったと出す・進捗を細かく出す（2026-12-07）。"""
from __future__ import annotations

import inspect
import re

from src.ui import analysis_mode as am
from src.ui import components


def test_fragment_notices_a_dead_worker():
    """1秒ごとの再描画（fragment）の中でスレッドの生死を見る。
    全体の再描画のときだけだと、落ちてもローディングが回り続けた。"""
    src = inspect.getsource(am.render)
    frag = src[src.index("def _progress_ui"):src.index("_progress_ui()\n")]
    assert "is_alive()" in frag and '_p["error"]' in frag


def test_worker_does_not_swallow_failures_silently():
    src = inspect.getsource(am._analysis_worker)
    silent = re.findall(r"except Exception:\n\s+pass", src)
    # 残してよいのはキャッシュの保存だけ（プロファイル1・語彙の書き戻し2）。
    # 失敗しても結果は変わらず、次回また計算するだけ。
    assert len(silent) <= 3, silent
    assert src.count("_warn(prog") >= 6


def test_warn_keeps_the_last_line_of_the_error():
    p = {}
    am._warn(p, "和訳", RuntimeError("line1\nHTTP 429 quota"))
    assert p["warnings"] == ["和訳：HTTP 429 quota"]


def test_card_shows_log_stall_and_warnings():
    h = components.loading_card_html(
        3, "x", server_secs=components.STALL_SECS + 5,
        log=[("和訳", 1.2)], phase="生成AI：ページ要約 2/6", warnings=["和訳：失敗"])
    assert "処理の記録" in h and "✓ 和訳" in h and "▶ 生成AI：ページ要約 2/6" in h
    assert "秒止まっています" in h and "和訳：失敗" in h
    calm = components.loading_card_html(3, "x", server_secs=5)
    assert "秒止まっています" not in calm and "うまくいかなかった" not in calm


def test_v5_avg_score_slide_accepts_kpi_objects(monkeypatch):
    """18枚版の平均スコア表：kpis_for は Kpi を返す。join で落ちていた。"""
    from types import SimpleNamespace

    from pptx import Presentation

    from src import kpi, report_v5
    topic = next(t for t in kpi.TOPIC_KPIS if kpi.kpis_for(t))
    ts = SimpleNamespace(empty=False, topics=[SimpleNamespace(
        name=topic, sentiment=0.7, sentiment_100=70.0, salience_pct=12.0)])
    ctx = SimpleNamespace(topic_score=ts)
    monkeypatch.setattr(report_v5, "_fit_rows", lambda rows, c, k: rows)
    report_v5._s07_avg_score(Presentation(), ctx)
