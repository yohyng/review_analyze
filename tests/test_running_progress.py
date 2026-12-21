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


def test_steps_match_the_actual_pipeline():
    """2026-12-07：旧画面時代の6工程（「収集中」と出るのに取得しない・和訳が
    無い・生成AIが最後の1工程に詰まっている）を実際の順の5工程にした。"""
    labels = [l for l, _ in components.LOADING_STEPS]
    assert labels == ["口コミを読み込み", "言語判定・和訳", "スコアを計算",
                      "文章を作成（生成AI）", "レポートを組み立て"]
    assert not any("収集" in l for l in labels)


def test_bar_advances_inside_a_step_and_shows_the_ai_counter():
    h0 = components.loading_card_html(3, "x")
    h1 = components.loading_card_html(3, "x", frac=0.5, counter="生成AI 6/12")
    assert ">60%<" in h0 and ">70%<" in h1 and "生成AI 6/12" in h1


def test_mark_counts_ai_calls():
    p = {"ai_total": 4}
    for ph in ("スライド生成", "生成AI：A", "生成AI：B"):
        am._mark(p, ph)
    assert p["ai_done"] == 2 and p["frac"] == 0.25


def test_language_marking_is_scoped_and_batched():
    """本番で「言語判定・和訳」が数十分止まって見えた（2026-12-07）。
    全施設・1件1文だったのを、対象施設だけ・同じ言語をまとめて1文にした。"""
    import sqlite3

    from src import db, translate

    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    db.init_db(c)
    ids = {}
    for name in ("対象", "比較", "無関係"):
        ids[name] = c.execute("INSERT INTO facility(name) VALUES(?)", (name,)).lastrowid
        for i in range(500):
            c.execute("INSERT INTO review(facility_id, review_id, text) VALUES(?,?,?)",
                      (ids[name], f"{name}{i}", "とても楽しかった" if i % 2 else "Great museum"))

    class Counting:
        def __init__(self, conn):
            self.conn, self.updates = conn, 0

        def execute(self, sql, args=()):
            if sql.lstrip().upper().startswith("UPDATE"):
                self.updates += 1
            return self.conn.execute(sql, args)

        def commit(self):
            self.conn.commit()

    cc = Counting(c)
    seen = []
    n = translate.mark_languages(cc, ["対象", "比較"], progress_cb=lambda i, t: seen.append(i))
    assert n == 1000
    assert cc.updates <= 6                    # 1000件を1件1文なら1000文
    assert seen and seen[-1] == 1000
    left = c.execute("SELECT COUNT(*) FROM review WHERE text_lang IS NULL").fetchone()[0]
    assert left == 500                        # 無関係な施設には触らない


def test_model_is_picked_from_the_list_when_the_default_is_gone():
    """2026-12-07：決め打ちの gemini-1.5-flash が提供終了で 404 になり全滅した。"""
    from src import llm
    models = [
        {"name": "models/gemini-2.0-flash", "supportedGenerationMethods": ["generateContent"]},
        {"name": "models/gemini-3.0-flash", "supportedGenerationMethods": ["generateContent"]},
        {"name": "models/gemini-3.0-flash-lite", "supportedGenerationMethods": ["generateContent"]},
        {"name": "models/gemini-3.5-flash-image", "supportedGenerationMethods": ["generateContent"]},
        {"name": "models/gemini-3.0-flash-preview-09", "supportedGenerationMethods": ["generateContent"]},
        {"name": "models/text-embedding-004", "supportedGenerationMethods": ["embedContent"]},
    ]
    assert llm.pick_model(models) == "gemini-3.0-flash"
    assert llm.pick_model([]) is None


def test_404_switches_model_and_retries(monkeypatch):
    from src import llm

    class R:
        def __init__(self, code, body=""):
            self.status_code, self.text = code, body

    calls = []

    def post(url, params=None, json=None, timeout=None):
        calls.append(url)
        return R(404) if "gone-model" in url else R(200)

    monkeypatch.setattr(llm, "_resolved_model", None)
    monkeypatch.setenv("GEMINI_MODEL", "")
    monkeypatch.setattr(llm, "DEFAULT_MODEL", "gone-model")
    monkeypatch.setattr(llm, "_discover_model", lambda k: "gemini-9-flash")
    monkeypatch.setattr(llm.requests, "post", post)
    assert llm._post({"contents": []}, "k", 5).status_code == 200
    assert "gemini-9-flash" in calls[-1] and llm.current_model() == "gemini-9-flash"


def test_no_hardcoded_model_endpoint_in_calls():
    import inspect
    from src import llm
    src = inspect.getsource(llm)
    assert src.count("requests.post(GEMINI_ENDPOINT") == 0


def test_warnings_are_not_truncated():
    long = "和訳：API エラー (404): models/gemini-1.5-flash is not found for API version v1beta"
    assert long in components.loading_card_html(3, "x", warnings=[long])


def test_translation_waits_and_retries_on_rate_limit(monkeypatch):
    """無料枠の上限で "Please retry in 40s" が返り、202件が原文のまま残った。"""
    import time

    from src import translate
    slept, calls = [], []

    def fake(chunk, key):
        calls.append(1)
        if len(calls) < 3:
            return {}, "API エラー (429): Please retry in 2.5s."
        return {rid: "訳" for rid, _ in chunk}, ""

    monkeypatch.setattr(translate, "_translate_batch", fake)
    monkeypatch.setattr(time, "sleep", lambda s: slept.append(s))
    got, err = translate._translate_with_retry([(1, "hi"), (2, "yo")], "k")
    assert err == "" and got == {1: "訳", 2: "訳"}
    assert slept == [3.5, 3.5]


def test_other_errors_are_not_retried(monkeypatch):
    from src import translate
    calls = []
    monkeypatch.setattr(translate, "_translate_batch",
                        lambda c, k: (calls.append(1), ({}, "API エラー (404): not found"))[1])
    assert translate._translate_with_retry([(1, "x")], "k")[1].startswith("API エラー (404)")
    assert len(calls) == 1


def test_translations_are_saved_in_few_statements():
    import sqlite3

    from src import db, translate
    c = sqlite3.connect(":memory:")
    db.init_db(c)
    fid = c.execute("INSERT INTO facility(name) VALUES('A')").lastrowid
    ids = [c.execute("INSERT INTO review(facility_id, review_id, text) VALUES(?,?,?)",
                     (fid, str(i), "Great")).lastrowid for i in range(450)]
    stmts = []
    c.set_trace_callback(lambda s: stmts.append(s) if s.startswith("UPDATE") else None)
    translate.save_translations(c, {i: f"訳{i}" for i in ids})
    assert len(stmts) == 3                    # 200件ずつ。1件1文なら450文
    assert c.execute("SELECT text_ja FROM review WHERE id=?", (ids[-1],)).fetchone()[0] == f"訳{ids[-1]}"


def test_parallel_run_saves_every_chunk(monkeypatch):
    import sqlite3

    from src import db, translate
    c = sqlite3.connect(":memory:", check_same_thread=False)
    c.row_factory = sqlite3.Row
    db.init_db(c)
    fid = c.execute("INSERT INTO facility(name) VALUES('A')").lastrowid
    for i in range(130):
        c.execute("INSERT INTO review(facility_id, review_id, text) VALUES(?,?,?)",
                  (fid, str(i), f"Great museum number {i}"))
    monkeypatch.setattr(translate, "_translate_batch",
                        lambda chunk, k: ({rid: f"訳:{t}" for rid, t in chunk}, ""))
    res = translate.run(c, "k", facility_name="A")
    assert (res.needed, res.translated, res.failed) == (130, 130, 0)
    assert c.execute("SELECT COUNT(*) FROM review WHERE text_ja IS NULL").fetchone()[0] == 0


def test_broken_json_splits_the_batch(monkeypatch):
    from src import translate

    def fake(chunk, key):
        if len(chunk) > 2:
            return {}, "JSONの解析に失敗しました"
        return {rid: "訳" for rid, _ in chunk}, ""

    monkeypatch.setattr(translate, "_translate_batch", fake)
    got, err = translate._translate_with_retry([(i, "x") for i in range(8)], "k")
    assert err == "" and sorted(got) == list(range(8))


def test_loose_json_parsing():
    from src import llm
    assert llm.parse_json_loose('前置き ```json\n{"a": [1, 2,],}\n``` 以上') == {"a": [1, 2]}
    assert llm.parse_json_loose('結果は {"x": 1} です') == {"x": 1}
    assert llm.parse_json_loose('{"x": 1') is None


def test_truncated_json_retries_with_a_bigger_budget_and_explains(monkeypatch):
    from src import llm

    class R:
        status_code = 200

        def __init__(self, text, finish):
            self._j = {"candidates": [{"finishReason": finish,
                                       "content": {"parts": [{"text": text}]}}]}

        def raise_for_status(self):
            pass

        def json(self):
            return self._j

    seen = []

    def post(payload, key, timeout):
        seen.append(payload["generationConfig"]["maxOutputTokens"])
        return R('{"plans": [{"title": "途中', "MAX_TOKENS")

    monkeypatch.setattr(llm, "_post", post)
    data, err = llm.call_json("p", "k", max_tokens=900)
    assert data is None and seen == [900, 1800]
    assert "途中で切れました" in err and "1800" in err


def test_rate_limit_wait_is_reported_and_daily_limit_fails_fast(monkeypatch):
    import time

    from src import translate
    msgs, calls = [], []

    def fake(chunk, key):
        calls.append(1)
        return ({}, "API エラー (429): Please retry in 30s.") if len(calls) == 1 \
            else ({rid: "訳" for rid, _ in chunk}, "")

    monkeypatch.setattr(translate, "_translate_batch", fake)
    monkeypatch.setattr(time, "sleep", lambda s: None)
    got, err = translate._translate_with_retry([(1, "x")], "k", msgs.append)
    assert err == "" and msgs and "31 秒待っています" in msgs[0]

    monkeypatch.setattr(translate, "_translate_batch",
                        lambda c, k: ({}, "API エラー (429): quota exceeded. Please retry in 7200s."))
    got, err = translate._translate_with_retry([(1, "x")], "k")
    assert "1日の上限" in err


def test_v5_report_does_not_need_an_llm_key():
    """キーが無いと「_comp2 が未定義」で18枚版が毎回落ちていた（2026-12-09）。"""
    import inspect
    src = inspect.getsource(am._analysis_worker)
    i = src.index("_comp2 = None")
    assert i < src.index("if akey and not _profile.empty:")


def test_gemini_calls_and_429s_are_counted(monkeypatch):
    """Gemini には残り回数を聞く口が無いので、呼んだ回数と 429 を自分で数える。"""
    from src import llm
    seen = []
    monkeypatch.setattr(llm, "_recorder", lambda k, n=1: seen.append(k))

    class R:
        status_code = 429
        text = ""

    monkeypatch.setattr(llm.requests, "post", lambda *a, **k: R())
    llm._post({"contents": []}, "k", 5)
    assert "gemini" in seen and "gemini_429" in seen
    assert any(x.startswith("gemini@") for x in seen)


def test_broken_json_split_is_bounded(monkeypatch):
    """崩れ続けても 40→20→10→5 で止める（本番で「10件を分けて訳し直し」のまま数分止まった）。"""
    from src import translate
    calls = []

    def fake(chunk, key):
        calls.append(len(chunk))
        return {}, "JSONの解析に失敗しました"

    monkeypatch.setattr(translate, "_translate_batch", fake)
    got, err = translate._translate_with_retry([(i, "x") for i in range(40)], "k")
    assert got == {} and "JSON" in err
    assert len(calls) == 1 + 2 + 4 + 8 and min(calls) == 5


def test_deadline_defers_instead_of_waiting(monkeypatch):
    """時間切れなら呼ばずに後回し（TIMEUP）。分析は止めない。"""
    import time
    from src import translate
    monkeypatch.setattr(translate, "_translate_batch",
                        lambda c, k: (_ for _ in ()).throw(AssertionError("呼ばない")))
    got, err = translate._translate_with_retry([(1, "x")], "k",
                                               deadline=time.monotonic() - 1)
    assert got == {} and err == translate.TIMEUP


def test_run_counts_deferred(monkeypatch, tmp_path):
    from src import db, translate
    conn = db.get_conn(str(tmp_path / "t.db"))
    db.init_db(conn)
    conn.execute("INSERT INTO facility(name) VALUES ('A')")
    fid = conn.execute("SELECT id FROM facility").fetchone()[0]
    for i in range(5):
        conn.execute("INSERT INTO review(facility_id, rating, text) VALUES (?, 5, ?)",
                     (fid, f"Great place number {i}"))
    conn.commit()
    monkeypatch.setattr(translate, "_translate_batch",
                        lambda c, k: (_ for _ in ()).throw(AssertionError("呼ばない")))
    res = translate.run(conn, "k", facility_name=["A"], budget_s=1e-9)
    assert res.deferred == 5 and res.failed == 0 and not res.error


def test_batch_input_is_json_and_uses_schema(monkeypatch):
    from src import llm, translate
    seen = {}

    def fake(prompt, key, **kw):
        seen.update(kw, prompt=prompt)
        return {"translations": [{"id": 1, "ja": "訳"}]}, ""

    monkeypatch.setattr(llm, "call_json", fake)
    got, err = translate._translate_batch([(1, 'He said "it\'s great"')], "k")
    assert got == {1: "訳"}
    assert '{"id": 1, "text": "He said \\"it\'s great\\""}' in seen["prompt"]
    assert seen["schema"] == translate.SCHEMA and seen["grow_on_max"] is False
