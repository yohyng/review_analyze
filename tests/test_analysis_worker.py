"""分析ワーカー(_analysis_worker)を Streamlit 無しでそのまま実行する統合テスト。

このテストが無かったせいで、受け渡し用 dict の名前が施設ループのローカル変数
`result`（TopicScoreResult）と衝突して
    TypeError: 'TopicScoreResult' object does not support item assignment
が本番でしか出なかった。ワーカーは render() のクロージャではなくモジュール関数
なので、ここから普通に呼べる。
"""
from __future__ import annotations

import threading
import traceback

import pytest
from pathlib import Path

from src import db, review_csv
from src.ui import analysis_mode

SRC = Path(analysis_mode.__file__)


def _mk_review(i: int, rating: int, text: str) -> review_csv.ParsedReview:
    return review_csv.ParsedReview(
        review_id=f"r{i}", rating=rating, text=text,
        review_date=f"2025-0{(i % 9) + 1}-01T00:00:00Z", reviewer_name=f"u{i}",
        local_guide=False, likes=None, owner_response="", owner_response_date="",
        subscores=[],
    )


_TEXTS = [
    "スタッフの対応がとても丁寧で気持ちよく過ごせました。展示も見応えがあります。",
    "館内が清潔で快適でした。案内表示も分かりやすく迷いません。",
    "料金のわりに展示内容が少なく物足りない。混雑していて疲れました。",
    "子どもが体験コーナーを楽しんでいました。駐車場が広くて助かります。",
    "静かな空間でゆっくり鑑賞できました。カフェの飲み物も美味しかったです。",
    "アクセスが少し不便でした。バスの本数が少ないので車が無いと厳しいです。",
]


@pytest.fixture
def db_path(tmp_path):
    """3施設・各6件の口コミを持つテスト用DBを作る。"""
    path = tmp_path / "reviews.db"
    conn = db.get_conn(path)
    db.init_db(conn)
    for fi, name in enumerate(("対象館", "競合A", "競合B")):
        fid = db.upsert_facility(
            conn, name, ftype="target" if fi == 0 else "comparison", category="美術館"
        )
        db.insert_reviews(conn, fid, [
            _mk_review(fi * 100 + i, (i % 5) + 1, t) for i, t in enumerate(_TEXTS)
        ])
    conn.commit()
    return path


def _prog(db_path, target="対象館", peers=None) -> dict:
    conn = db.get_conn(db_path)
    fid = conn.execute("SELECT id FROM facility WHERE name = ?", (target,)).fetchone()["id"]
    rows = conn.execute(
        "SELECT rating, text FROM review WHERE facility_id = ?", (fid,)
    ).fetchall()
    revs = [(r["rating"], r["text"] or "") for r in rows]
    names = [r["name"] for r in conn.execute("SELECT name FROM facility").fetchall()]
    return {
        "step": 2, "detail": "", "running": True, "done": False, "error": None,
        "_target": target, "_an_mode": "compare", "_axis": "comparison_avg",
        "_specific_name": None, "_api_key": "",          # 空 → LLMを呼ばない
        "_revs": revs, "_n_rev": len(revs),
        "_n_with_text": sum(1 for _, t in revs if t.strip()),
        "_all_names": names, "_prof_key": f"_vb_profile_{target}",
        "_cached_profile": None, "_cached_matrix": None,
        "_matrix_ss_key": "_vb_matrix_test", "_peers_for_bundle": peers,
        "_db_path": db_path,
    }


def test_worker_runs_end_to_end(db_path):
    prog = _prog(db_path)
    analysis_mode._analysis_worker(prog)

    assert prog["error"] is None, prog["error"]
    assert prog["done"] is True
    from src.ui import components as _c
    assert prog["step"] == len(_c.LOADING_STEPS)      # 完了＝全工程を過ぎた位置

    out = prog["result"]
    # メインスレッドが session_state へ流し込むキーが揃っていること
    for key in ("an_preview", "an_result_path", "an_topic_list", "an_topic_score",
                "analysis_target", "insights", "insights_facility", "an_axis",
                "an_specific_name", "an_peers_used"):
        assert key in out, f"missing {key}"

    assert out["analysis_target"] == "対象館"
    assert out["an_preview"]["target"] == "対象館"
    assert out["an_preview"]["n_reviews"] == len(_TEXTS)

    # プロファイルと感情スコア行列もセッションキャッシュとして返る
    assert out["_vb_profile_対象館"].facility_name == "対象館"
    assert set(out["_vb_matrix_test"]) == {"対象館", "競合A", "競合B"}

    # PPTX が実際に生成されている
    from pathlib import Path
    assert Path(out["an_result_path"]).exists()
    assert Path(out["an_result_path"]).stat().st_size > 0


def test_worker_result_is_a_plain_dict_not_a_score_object(db_path):
    """受け渡し用 dict が施設ループの result で潰されていないこと（回帰）。"""
    prog = _prog(db_path)
    analysis_mode._analysis_worker(prog)
    assert prog["error"] is None, prog["error"]
    assert isinstance(prog["result"], dict)


def test_worker_populates_db_caches_and_reuses_them(db_path):
    """1回目で topic_score_cache / text_profile_cache が埋まり、2回目で再利用される。"""
    conn = db.get_conn(db_path)
    assert conn.execute("SELECT COUNT(*) FROM topic_score_cache").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM text_profile_cache").fetchone()[0] == 0

    analysis_mode._analysis_worker(_prog(db_path))

    assert conn.execute("SELECT COUNT(*) FROM topic_score_cache").fetchone()[0] == 3
    # TF-IDF は比べる施設しだいで変わる（鍵に比較相手が無い）ので保存しない
    assert conn.execute("SELECT COUNT(*) FROM text_profile_cache").fetchone()[0] == 0

    # 2回目: 全施設がDBキャッシュから復元される
    prog2 = _prog(db_path)
    analysis_mode._analysis_worker(prog2)
    assert prog2["error"] is None, prog2["error"]
    matrix = prog2["result"]["_vb_matrix_test"]
    assert all(r.backend == "db_cache" for r in matrix.values()), \
        {n: r.backend for n, r in matrix.items()}

    # キャッシュ経由でもスコアは一致する（決定的であること）
    assert matrix["対象館"].sentiment_by_topic() == \
        prog2["result"]["an_topic_score"].sentiment_by_topic()


def test_worker_competitor_mode_restricts_bundle_scope(db_path):
    prog = _prog(db_path, peers=["競合A"])
    analysis_mode._analysis_worker(prog)
    assert prog["error"] is None, prog["error"]

    b = prog["result"]["an_preview"]
    assert b["comparison_scope"] == "competitor"
    assert b["total_fac"] == 2               # 対象館 + 競合A のみ（競合B は母数外）
    assert b["peer_names"] == ["競合A"]
    assert prog["result"]["an_peers_used"] == ["競合A"]


def test_worker_handles_unknown_facility_gracefully(db_path):
    """DBに無い施設名でも落ちない（空プロファイル・空スコアで完走する）。"""
    prog = _prog(db_path)
    prog["_target"] = "存在しない施設"
    analysis_mode._analysis_worker(prog)

    assert prog["error"] is None, prog["error"]
    assert prog["done"] is True
    assert prog["result"]["an_preview"]["n_reviews"] == 0


def test_worker_reports_error_instead_of_raising(db_path):
    """例外はスレッドを殺さず prog["error"] に入る（メインスレッドが表示する）。"""
    prog = _prog(db_path)
    del prog["_all_names"]          # 必須キー欠落 → KeyError
    analysis_mode._analysis_worker(prog)

    assert prog["done"] is False
    assert prog["error"] and "Traceback" in prog["error"]
    assert "_all_names" in prog["error"]


def test_worker_survives_being_run_in_a_bare_thread(db_path):
    """実運用と同じ、ScriptRunContext を持たない素のスレッドで完走すること。"""
    prog = _prog(db_path)
    t = threading.Thread(target=analysis_mode._analysis_worker, args=(prog,), daemon=True)
    t.start()
    t.join(timeout=180)

    assert not t.is_alive(), "worker thread hung"
    assert prog["error"] is None, prog["error"]
    assert prog["done"] is True
    assert isinstance(prog["result"], dict)


# --------------------------------------------------------------------------- #
# トークナイザのスレッド安全性 — janome の Tokenizer は共有できない
# --------------------------------------------------------------------------- #
def test_tokenize_is_safe_from_multiple_threads():
    """共有トークナイザを並行で叩いても壊れないこと。

    janome 0.5.0 の Tokenizer はスレッドセーフではなく、共有インスタンスを
    複数スレッドから同時に呼ぶと内部の格子が壊れて
        IndexError: list index out of range (janome/lattice.py)
    で落ちる。分析はバックグラウンドスレッドで走り、別施設の分析を続けて
    始めるとワーカーが2本同時に動きうるため、実際に本番で発生した。
    """
    from src import text_analysis

    texts = [
        "スタッフの接客がとても丁寧で、笑顔の対応が気持ちよかったです。"
        "展示のクオリティが高く、完成度に驚きました。",
        "混雑していて騒がしく、落ち着かない空間でした。"
        "料金が高く、値段に見合わない妥当性のなさでした。",
        "駅から近く立地が便利で、アクセスが良好です。"
        "圧巻の世界観で没入でき、非日常の感動がありました。",
    ] * 40

    text_analysis._tok()          # 本番と同じく1インスタンスを共有させる
    errors: list = []
    counts: list = []

    def work(offset: int) -> None:
        try:
            counts.append(sum(len(text_analysis.tokenize(t))
                              for t in texts[offset::4]))
        except Exception:
            errors.append(traceback.format_exc())

    threads = [threading.Thread(target=work, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=120)

    assert not errors, errors[0]
    assert sum(counts) > 0


def test_tokenize_returns_the_same_result_under_contention():
    """直列でも並行でも結果が変わらないこと。"""
    from src import text_analysis

    text = ("展示の種類が豊富で、選択肢の幅広さが良かったです。"
            "デザインが洗練されていて美しく、映える眺めでした。")
    expected = text_analysis.tokenize(text)

    results: list = []

    def work() -> None:
        results.append(text_analysis.tokenize(text))

    threads = [threading.Thread(target=work) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)

    assert len(results) == 6
    assert all(r == expected for r in results)


# --------------------------------------------------------------------------- #
# 中止フラグ — 別の分析が始まったら古いワーカーは手を引く
# --------------------------------------------------------------------------- #
def test_worker_stops_when_cancelled(db_path):
    """cancelled が立っていたら、施設ループの途中で抜けて結果を残さない。"""
    prog = _prog(db_path)
    prog["cancelled"] = True
    analysis_mode._analysis_worker(prog)

    assert prog["error"] is None
    assert prog.get("done") is not True
    assert "result" not in prog


def test_worker_completes_when_not_cancelled(db_path):
    prog = _prog(db_path)
    assert prog.get("cancelled") is None
    analysis_mode._analysis_worker(prog)
    assert prog["done"] is True


def test_running_screen_cancels_other_analyses():
    """新しい分析を始めるとき、走っている別施設のワーカーに中止を伝える。"""
    src = SRC.read_text(encoding="utf-8")
    assert '_old["cancelled"] = True' in src
    assert 'k.startswith("_vb_prog_")' in src
    # ワーカー側にも確認箇所がある
    body = _worker_source_for_cancel()
    assert body.count('prog.get("cancelled")') >= 2


def _worker_source_for_cancel() -> str:
    text = SRC.read_text(encoding="utf-8")
    start = text.index("def _analysis_worker(")
    end = text.index("\ndef ", start + 1)
    return text[start:end]


# --------------------------------------------------------------------------- #
# 形態素解析キャッシュ — 同じ本文を二度解析しない
# --------------------------------------------------------------------------- #
def test_token_cache_returns_the_same_tokens(tmp_path):
    from src import text_analysis
    text_analysis.clear_token_cache()
    text = "スタッフの接客がとても丁寧で、笑顔の対応が気持ちよかったです。"
    first = text_analysis.tokenize(text)
    second = text_analysis.tokenize(text)
    assert first == second and first


def test_token_cache_returns_a_copy_so_callers_cannot_corrupt_it():
    """呼び出し側が返り値を壊してもキャッシュが汚れないこと。"""
    from src import text_analysis
    text_analysis.clear_token_cache()
    text = "展示のクオリティが高く、完成度に驚きました。"
    got = text_analysis.tokenize(text)
    got.append("よごし")
    assert "よごし" not in text_analysis.tokenize(text)


def test_token_cache_round_trips_through_the_database(tmp_path):
    """DBに保存して読み直しても同じ結果になる。"""
    from src import text_analysis
    conn = db.get_conn(tmp_path / "t.db")
    db.init_db(conn)

    text_analysis.clear_token_cache()
    text = "駅から近く立地が便利で、アクセスが良好です。"
    expected = text_analysis.tokenize(text)
    saved = text_analysis.flush_token_cache(conn)
    assert saved >= 1

    text_analysis.clear_token_cache()
    loaded = text_analysis.load_token_cache(conn)
    assert loaded >= 1
    # 読み込み済みなので、トークナイザを呼ばずに同じ結果が返る
    assert text_analysis.tokenize(text) == expected


def test_flush_only_writes_newly_analysed_entries(tmp_path):
    from src import text_analysis
    conn = db.get_conn(tmp_path / "t.db")
    db.init_db(conn)
    text_analysis.clear_token_cache()

    text_analysis.tokenize("静かで落ち着く空間で、ゆったり快適に過ごせました。")
    assert text_analysis.flush_token_cache(conn) >= 1
    # 2回目は新規が無いので何も書かない
    assert text_analysis.flush_token_cache(conn) == 0


def test_worker_loads_and_saves_the_token_cache(db_path):
    """ワーカーが分析の前後でキャッシュを読み書きする。"""
    from src import text_analysis
    conn = db.get_conn(db_path)
    assert conn.execute("SELECT COUNT(*) FROM token_cache").fetchone()[0] == 0

    text_analysis.clear_token_cache()
    analysis_mode._analysis_worker(_prog(db_path))
    n1 = conn.execute("SELECT COUNT(*) FROM token_cache").fetchone()[0]
    assert n1 > 0, "解析結果がDBに保存されていない"

    # 2回目は新たに解析するものが無いので件数が増えない
    text_analysis.clear_token_cache()
    analysis_mode._analysis_worker(_prog(db_path))
    assert conn.execute("SELECT COUNT(*) FROM token_cache").fetchone()[0] == n1


def test_token_cache_survives_a_failed_analysis(db_path):
    """途中で失敗しても、そこまでに解析したぶんは保存される。"""
    from src import text_analysis
    conn = db.get_conn(db_path)
    text_analysis.clear_token_cache()

    prog = _prog(db_path)
    # 形態素解析が終わったあとで落ちるキーを外す
    # （_all_names は解析前に読まれるので、そこで落とすと何も解析されない）
    del prog["_matrix_ss_key"]
    analysis_mode._analysis_worker(prog)

    assert prog["error"]
    assert conn.execute("SELECT COUNT(*) FROM token_cache").fetchone()[0] > 0


# --------------------------------------------------------------------------- #
# ⑤-b〜⑤-d の LLM 結果が捨てられていないこと
#
#   変化点の説明・代表口コミ・企画仮説は LLM に書かせているが、その結果を
#   build_bundle に渡し忘れていた（呼ぶだけ呼んで捨てていた）。
#   ・LLM の待ち時間だけ払って何も得ていない
#   ・スライドは黙って fallback の文章になる（エラーも出ないので気づけない）
#   同じ渡し忘れを二度やらないための番人。
# --------------------------------------------------------------------------- #
def _bundle_call_kwargs() -> set[str]:
    """ワーカー内の preview.build_bundle(...) に渡しているキーワード名。"""
    import ast

    tree = ast.parse(SRC.read_text(encoding="utf-8"))
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, ast.FunctionDef) and n.name == "_analysis_worker")
    for node in ast.walk(fn):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "build_bundle"):
            return {k.arg for k in node.keywords if k.arg}
    raise AssertionError("ワーカーが preview.build_bundle を呼んでいない")


def test_worker_passes_llm_results_into_the_bundle():
    assert {"change_points", "voices_result", "discussion_result"} <= _bundle_call_kwargs(), (
        "⑤-b〜⑤-d で作った変化点・代表口コミ・企画仮説を build_bundle に渡していない。"
        "渡さないと LLM を呼んだ時間が丸ごと無駄になり、スライドは無言で fallback になる。"
    )


def test_worker_reuses_the_profile_for_the_pptx():
    """PPTX 生成側で TF-IDF をやり直さない（②の結果を渡す）。"""
    import ast

    tree = ast.parse(SRC.read_text(encoding="utf-8"))
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, ast.FunctionDef) and n.name == "_analysis_worker")
    for node in ast.walk(fn):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "build_report"):
            assert "profile" in {k.arg for k in node.keywords if k.arg}, (
                "build_report に profile を渡していない。渡さないと report 側が "
                "build_profile を呼び直し、トークンキャッシュが冷えていると数十秒かかる。"
            )
            return
    raise AssertionError("ワーカーが report.build_report を呼んでいない")


def test_build_report_does_not_rebuild_a_given_profile(db_path, tmp_path):
    """profile を渡したら text_analysis.build_profile を呼ばないこと。"""
    from src import report, text_analysis

    conn = db.get_conn(db_path)
    prof = text_analysis.build_profile(conn, "対象館", top_n=20)

    calls = []
    orig = text_analysis.build_profile
    text_analysis.build_profile = lambda *a, **k: (calls.append(a) or orig(*a, **k))
    try:
        report.build_report(conn, "対象館", profile=prof,
                            output_path=tmp_path / "x.pptx")
    finally:
        text_analysis.build_profile = orig
    assert calls == [], "profile を渡したのに build_profile を呼び直している"


# --------------------------------------------------------------------------- #
# 進捗の可観測性
#
#   ローディングカードの経過秒は CSS アニメーションなので、サーバが止まって
#   いてもブラウザ側で数字だけ増え続ける。どの工程で待っているのかを
#   サーバ側の時刻で示せるようにしておく。
# --------------------------------------------------------------------------- #
def test_mark_records_phase_and_duration():
    prog: dict = {}
    analysis_mode._mark(prog, "A")
    assert prog["phase"] == "A" and prog["phase_started"] > 0
    prog["phase_started"] -= 2.0            # 2秒前に始まったことにする
    analysis_mode._mark(prog, "B")
    assert prog["phase"] == "B"
    assert prog["timings"][0][0] == "A"
    assert prog["timings"][0][1] >= 2.0


def test_worker_marks_every_step(db_path):
    """⑥が「PowerPoint生成中」のまま何分も黙る状態にならないこと。"""
    prog = _prog(db_path)
    analysis_mode._analysis_worker(prog)
    assert not prog.get("error"), prog.get("error")
    phases = [p for p, _s in prog.get("timings", [])]
    for want in ("テキストプロファイル", "スライド生成", "スライド組み立て",
                 "語彙キャッシュ書き戻し"):
        assert want in phases, f"{want} の計測が無い（{phases}）"


def test_loading_card_shows_server_side_elapsed():
    from src.ui import components

    html = components.loading_card_html(4, "生成中", server_secs=847)
    assert "847 秒経過" in html
    # サーバ側の値を出すときは、CSSだけで進む偽の経過秒は出さない
    assert 'class="vb-timer"' not in html
    assert 'class="vb-timer"' in components.loading_card_html(4, "生成中")


# --------------------------------------------------------------------------- #
# ⑤-e ページ要約が通常の分析でも作られること
#
#   2026-11-29 まで slide_summary.build_all は管理モードからしか呼ばれて
#   おらず、普通に分析した人のレポートは、スライド2・3詳細・4・5詳細・8の
#   文章が空のまま出ていた。しかもエラーは出ない（空欄が出るだけ）。
#   さらに build_bundle は生成前に slide_summaries を読むので、生成後に
#   **入れ直さないと全部捨てられる**。両方の番人。
# --------------------------------------------------------------------------- #
def _worker_src():
    import ast

    tree = ast.parse(SRC.read_text(encoding="utf-8"))
    return next(n for n in ast.walk(tree)
                if isinstance(n, ast.FunctionDef) and n.name == "_analysis_worker")


def test_worker_generates_the_page_summaries():
    import ast

    fn = _worker_src()
    assert any(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
               and n.func.attr == "build_all" for n in ast.walk(fn)), (
        "ワーカーが slide_summary.build_all を呼んでいない。呼ばないと "
        "スライド2・3詳細・4・5詳細・8は文章が空のまま出る（エラーは出ない）。"
    )


def test_worker_puts_the_generated_summaries_back_into_the_bundle():
    import ast

    fn = _worker_src()
    hit = False
    for n in ast.walk(fn):
        if not isinstance(n, ast.Assign):
            continue
        for t in n.targets:
            if (isinstance(t, ast.Subscript)
                    and isinstance(t.slice, ast.Constant)
                    and t.slice.value == "slide_summaries"):
                hit = True
    assert hit, (
        "生成したページ要約を bundle に入れ直していない。build_bundle は "
        "生成前に読んでいるので、入れ直さないと生成結果が丸ごと捨てられる。"
    )


def test_only_chosen_facilities_are_scored(db_path):
    """2026-12-07：毎回 DB の全施設を計算していた。選んだ施設だけにする。"""
    conn = db.get_conn(db_path)
    prog = _prog(db_path, peers=["競合A"])
    analysis_mode._analysis_worker(prog)
    assert prog["error"] is None, prog["error"]
    assert conn.execute("SELECT COUNT(*) FROM topic_score_cache").fetchone()[0] == 2
    b = prog["result"]["an_preview"]
    # カテゴリ別の順位も「自施設＋選んだ施設」の中（以前は DB 全施設）
    assert all((c.total or 0) <= 2 for c in b["category_scores"])


def test_calibration_reference_can_differ_from_the_scored_set():
    from src import topic_score as ts

    def res(v):
        return ts.TopicScoreResult(
            topics=[ts.TopicScore(name="展示", weight=1, avg_score=v, total_score=v,
                                  salience=1.0, sentiment=v / 100)],
            overall_score=v, n_reviews=10, n_sentences=10, backend="lightweight",
            empty=False)
    ref = {f"f{i}": res(40 + i * 3) for i in range(10)}
    mine = {"f9": ref["f9"]}
    a, ok = ts.calibrate_matrix(dict(mine), reference=ref)
    b, _ = ts.calibrate_matrix(dict(ref))
    assert ok and a["f9"].sentiment_by_topic() == b["f9"].sentiment_by_topic()
