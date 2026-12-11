"""Admin-mode pages (dashboard / facilities / import / analysis / settings /
KAIZODE / account) for VoiceBAUM.

Extracted from app.py. render() is called once per Streamlit rerun when
app_mode != "analysis" AND the user is authenticated (the login gate in
app.py st.stop()s earlier otherwise). The sidebar that sets admin_page still
lives in app.py and runs before this.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import tempfile
import time
from html import escape


def _n_topics() -> int:
    """評価軸の数。**固定値を書かない**（22→25 のときに文面が取り残された）。"""
    from src import topic_score  # noqa: PLC0415

    return len(topic_score.DEFAULT_TOPICS)
from pathlib import Path

import pandas as pd
import plotly.express as px
import streamlit as st

from .markup import html as _html

from src import (
    analysis, auth, charts, config, csv_profiler, db, dummy_data, geocode,
    images, kaizode, llm, places_usage, preview, report, review_csv,
    score_excel, scoring,
    places, search, text_analysis, topic_score, topics, warmup,
)
from src.ui import components, data
from src.ui.theme import ACCENT, ACCENT_RING, ACCENT_SOFT

logger = logging.getLogger("voicebaum")


def _save_reason(exc: Exception) -> str:
    """保存に失敗した理由を、口コミ本文を出さずに1行で。

    DB のエラー文には SQL とテーブル名しか出ないので、そのまま見せてよい。
    よく出るものだけ日本語に言い換える（英語のままだと原因が伝わらない）。
    """
    msg = str(exc) or exc.__class__.__name__
    low = msg.lower()
    if "unique constraint failed" in low:
        return ("同じ口コミIDが重なっています。"
                "CSVに同じ口コミが2回入っていないか確認してください "
                f"［{msg}］")
    if "no such table" in low or "no such column" in low:
        return f"DBの構造が古い可能性があります［{msg}］"
    if "too large" in low or "payload" in low:
        return f"1回に送るデータが大きすぎます［{msg}］"
    if isinstance(exc, (TimeoutError,)) or "timeout" in low:
        return f"DBへの接続がタイムアウトしました［{msg}］"
    return msg


def _is_test_dataset(d: dict) -> bool:
    """接続の確認などで作ったテスト用のデータセットか（一覧で既定では隠す）。"""
    import re  # noqa: PLC0415
    nm = str(d.get("dataset_name") or "")
    return (nm.startswith(("接続検証_", "URL形式検証_", "テスト_"))
            or bool(re.search(r"_1\d{12}$", nm)))


def render():
    conn = data.get_conn()
    _all_facility_names = data.all_facility_names
    _facility_card = components.facility_card
    _loading_card_html = components.loading_card_html
    _review_counts = data.review_counts
    _facility_meta = data.facility_meta
    _selected_card_html = components.selected_card_html
    _topic_sig = data.topic_sig
    _topic_matrix_cached = data.topic_matrix_cached
    _photo_from_db = data.photo_from_db
    _infer_facilities_cached = data.infer_facilities_cached
    _parse_reviews_cached = data.parse_reviews_cached
    _page = st.session_state["admin_page"]
    # グループの中のページはここのタブで切り替える（admin_nav）
    from src.ui import admin_nav
    admin_nav.tabs()

    # ══════════════════════════════════════════════════════════════════════ #
    # ダッシュボード
    # ══════════════════════════════════════════════════════════════════════ #
    if _page == "dashboard":
        _html('<div class="vb-step">管理モード</div>'
            '<h1 class="vb-h1">ダッシュボード</h1>')

        overview = data.facility_overview()
        n_fac = len(overview)
        n_reviews = sum(r["口コミ数"] for r in overview)
        n_no_data = sum(1 for r in overview if r["口コミ数"] == 0)

        _kc1, _kc2, _kc3, _kc4 = st.columns(4)
        _kc1.metric("登録施設", f"{n_fac} 件")
        _kc2.metric("総口コミ", f"{n_reviews} 件")
        _kc3.metric("未分析施設", f"{n_no_data} 件")
        _kc4.metric("アプリバージョン", config.APP_VERSION)

        # API の使用状況（2026-12-11）。各サービスの上限・無料枠に対して今どこにいるか
        from src import api_status as _as  # noqa: PLC0415
        st.divider()
        _ah1, _ah2 = st.columns([4, 1], vertical_alignment="center")
        _ah1.subheader("API の使用状況")
        _ah2.button("詳しく・上限を設定 →", key="dash_api_more", width="stretch",
                    on_click=admin_nav._go, args=("usage",))
        _html(components.api_status_cards_html(_as.collect(conn)))
        st.caption("数字はこのアプリが数えた回数と、各サービスの公開されている上限・無料枠・"
                   "単価から出した目安です。正確な請求額は各サービスの管理画面で確認してください。")

        if overview:
            # 「施設別の口コミ件数」（上位10施設の棒グラフ）は外した（2026-12-11 利用者の判断）。
            # 件数は下の施設一覧で並べ替えて見られる。
            st.divider()
            st.subheader("施設一覧")
            st.dataframe(
                pd.DataFrame(overview).drop(columns=["id"]),
                width="stretch",
                hide_index=True,
            )
        else:
            st.info(
                "まだデータがありません。「施設と口コミ → CSV・Excel 取り込み」からCSVを投入してください。"
            )

    # ══════════════════════════════════════════════════════════════════════ #
    # 施設管理
    # ══════════════════════════════════════════════════════════════════════ #
    elif _page == "facilities":
        _html('<div class="vb-step">管理モード</div>'
            '<h1 class="vb-h1">施設管理</h1>')
        overview = data.facility_overview()
        if not overview:
            st.info("まだデータがありません。")
            st.markdown("👉 **施設と口コミ → CSV・Excel 取り込み** から口コミCSVを投入してください。")
        else:
            st.dataframe(
                pd.DataFrame(overview).drop(columns=["id"]),
                width="stretch",
                hide_index=True,
            )

            # 「口コミ0件の施設」欄は外した（2026-12-11 利用者の判断）。名前だけの登録の
            # 多くは旧い Excel 取り込みの名残り（【全体】・知覚価値 など）で、施設選択の
            # 候補には出さないようにした（setup_screen の _real_uncollected）。
            st.divider()
            st.subheader("施設の操作")
            _del_names = [f["施設名"] for f in overview]
            _dc1, _dc2 = st.columns([3, 1])
            with _dc1:
                _del_target = st.selectbox("操作対象の施設", _del_names, key="del_target")
            with _dc2:
                _html("<br>")
                if st.button("🗑️ 削除", key="del_btn", type="secondary"):
                    st.session_state["del_confirm"] = _del_target

            if st.session_state.get("del_confirm") == _del_target:
                st.warning(
                    f"「{_del_target}」とその口コミデータをすべて削除します。元に戻せません。"
                )
                _yc1, _yc2 = st.columns(2)
                with _yc1:
                    if st.button("⚠️ はい、削除する", type="primary", key="del_yes"):
                        _del_fid = conn.execute(
                            "SELECT id FROM facility WHERE name = ?", (_del_target,)
                        ).fetchone()
                        if _del_fid:
                            db.delete_facility(conn, _del_fid["id"])
                            data.clear_list_caches()   # 一覧・施設カードを即時に
                        st.session_state.pop("del_confirm", None)
                        st.success(f"「{_del_target}」を削除しました。")
                        st.rerun()
                with _yc2:
                    if st.button("キャンセル", key="del_no"):
                        st.session_state.pop("del_confirm", None)
                        st.rerun()

    # ══════════════════════════════════════════════════════════════════════ #
    # データ取り込み
    # ══════════════════════════════════════════════════════════════════════ #
    elif _page == "import":
        _html('<div class="vb-step">管理モード</div>'
            '<h1 class="vb-h1">データ取り込み</h1>')
        tab_csv, tab_excel = st.tabs(["📄 口コミ CSV", "📊 スコア Excel"])

        # ── CSV tab ─────────────────────────────────────────────────────── #
        with tab_csv:
            st.caption(
                "KAIZODE などからDLした口コミCSV/TSVを投げ込みます（施設名は手入力）。"
            )

            uploaded = st.file_uploader(
                "口コミ CSV / TSV", type=["csv", "tsv", "txt"], key="csv_upload"
            )

            inferred = []
            if uploaded:
                # ファイル内容でキャッシュ（チェック操作の再実行ごとに再解析しない）
                try:
                    inferred = _infer_facilities_cached(uploaded.getvalue())
                except Exception as _e:
                    inferred = []
                    logger.exception("infer_facilities failed")
                    st.error(f"ファイルの解析に失敗しました: {_e}")

            if len(inferred) > 1:
                sel_key = "csv_facilities_checked"
                inferred_keys = {f["key"] for f in inferred}
                if sel_key not in st.session_state or set(st.session_state[sel_key]) != inferred_keys:
                    st.session_state[sel_key] = {f["key"]: True for f in inferred}

                st.markdown(f"**{len(inferred)} 施設が見つかりました。取り込む施設を選んでください。**")
                c1, c2, _ = st.columns([1, 1, 3])
                with c1:
                    if st.button("✅ すべて選択", width="stretch"):
                        for k in st.session_state[sel_key]:
                            st.session_state[sel_key][k] = True
                        st.rerun()
                with c2:
                    if st.button("☐ すべて解除", width="stretch"):
                        for k in st.session_state[sel_key]:
                            st.session_state[sel_key][k] = False
                        st.rerun()

                st.markdown("")
                for _f in inferred:
                    _r = f"★{_f['avg_rating']}" if _f["avg_rating"] else ""
                    label = f"**{_f['name']}** — {_f['count']}件　{_r}"
                    st.session_state[sel_key][_f["key"]] = st.checkbox(
                        label,
                        value=st.session_state[sel_key].get(_f["key"], True),
                        key=f"fac_check_{_f['key']}",
                    )

                selected_fac = [f for f in inferred if st.session_state[sel_key].get(f["key"], False)]
                st.divider()

                if selected_fac:
                    col1, col2 = st.columns([1, 1])
                    with col1:
                        ftype_label = st.radio(
                            "種別",
                            list(config.FACILITY_TYPES.values()),
                            horizontal=True,
                            key="csv_ftype_multi",
                        )
                    with col2:
                        _cap = int(st.number_input(
                            "1施設あたり最大件数（0=全件）",
                            min_value=0, value=0, step=100, key="csv_cap_multi",
                            help="比較施設が多い/口コミが膨大なときに1施設の取り込み件数を"
                                 "制限します（新しい順）。クラウドで一気に大量投入すると"
                                 "重くなるため。0 で全件取り込み。",
                        ))
                    ftype = next(k for k, v in config.FACILITY_TYPES.items() if v == ftype_label)

                    if st.button(
                        f"💾 {len(selected_fac)} 施設を保存する",
                        type="primary", width="stretch", key="csv_save_multi",
                    ):
                        _total_fac = len(selected_fac)
                        with st.status(
                            f"保存中... 0 / {_total_fac} 完了", expanded=True
                        ) as status:
                            # ① ファイルは1回だけ解析して施設ごとに振り分ける
                            #    （施設数ぶん再解析するとO(n²)になり大きいファイルで力尽きる）
                            status.write("📖 ファイルを1回だけ解析中...")
                            _grouped = None
                            try:
                                _grouped = review_csv.parse_reviews_grouped(uploaded.getvalue())
                            except Exception as e:
                                status.update(label=f"❌ 解析に失敗しました: {e}", state="error")

                            if _grouped is not None:
                                _pb = st.progress(0.0, text=f"0 / {_total_fac} 施設")
                                _n_ok = _n_rev = _n_dup = 0
                                # ② 以降はDB書き込みのみ（再解析なし）
                                for i, chosen_fac in enumerate(selected_fac, 1):
                                    _entry = _grouped.get(chosen_fac["key"])
                                    if not _entry:
                                        status.write(f"⏭️ {chosen_fac['name']}: 該当データなし")
                                    else:
                                        _result = _entry[1]
                                        _revs = _result.reviews
                                        if _cap and len(_revs) > _cap:
                                            # 新しい順に上限まで（比較施設はサンプルで十分）
                                            _revs = sorted(
                                                _revs, key=lambda r: r.review_date or "",
                                                reverse=True,
                                            )[:_cap]
                                        try:
                                            fid = db.upsert_facility(
                                                conn, chosen_fac["name"], ftype=ftype,
                                                category=_result.category,
                                                general_rating=_result.general_rating,
                                                total_reviews=_result.total_reviews,
                                            )
                                            inserted, skipped = db.insert_reviews(
                                                conn, fid, _revs
                                            )
                                            try:
                                                scoring.compute_and_store(conn, fid)
                                            except Exception:
                                                # スコア算出は任意（失敗しても取り込みは成功）
                                                logger.warning(
                                                    "score compute failed for %s",
                                                    chosen_fac["name"],
                                                )
                                            _n_ok += 1
                                            _n_rev += inserted
                                            _n_dup += skipped
                                            status.write(
                                                f"✅ {chosen_fac['name']}: {inserted:,}件保存"
                                                f"（重複{skipped:,}件）"
                                            )
                                        except Exception as e:
                                            status.write(f"❌ {chosen_fac['name']}: {e}")
                                    _pb.progress(i / _total_fac, text=f"{i} / {_total_fac} 施設")
                                    status.update(label=f"保存中... {i} / {_total_fac} 完了")

                                _pb.empty()
                                status.update(
                                    label=f"✅ {_n_ok} / {_total_fac} 施設・計 {_n_rev:,} 件を保存"
                                          f"（重複 {_n_dup:,} 件スキップ）",
                                    state="complete",
                                )
                                data.clear_list_caches()
                                st.balloons()
                else:
                    st.warning("施設を1つ以上選択してください。")

            elif len(inferred) == 1:
                _f = inferred[0]
                _r = f" / 平均 ★{_f['avg_rating']}" if _f["avg_rating"] else ""
                st.info(f"📍 推定施設: **{_f['name']}** — {_f['count']}件{_r}")
                if _f["name"] and not st.session_state.get("csv_fac_confirm"):
                    if st.button(f"施設名に「{_f['name']}」を使う", key="autofill_single"):
                        st.session_state["csv_fac_confirm"] = _f["name"]
                        st.rerun()

                col1, col2 = st.columns(2)
                with col1:
                    facility_name_input = st.text_input(
                        "施設名（手入力・必須）",
                        placeholder="例: 風の海",
                        key="csv_fac_input",
                    )
                with col2:
                    ftype_label = st.radio(
                        "種別", list(config.FACILITY_TYPES.values()), horizontal=True
                    )
                ftype = next(k for k, v in config.FACILITY_TYPES.items() if v == ftype_label)

                if facility_name_input.strip():
                    existing = analysis.facility_names(conn)
                    hints = search.suggest(facility_name_input.strip(), existing)
                    if hints:
                        st.info("DBにこんな施設が見つかりました")
                        cols = st.columns(len(hints))
                        for col, h in zip(cols, hints):
                            with col:
                                if st.button(f"✅ {h}", key=f"hint_{h}"):
                                    st.session_state["csv_fac_confirm"] = h

                facility_name = st.session_state.get(
                    "csv_fac_confirm", facility_name_input
                ).strip()

                if facility_name and facility_name != facility_name_input.strip():
                    st.success(f"施設名: **{facility_name}** を使用します")

                if uploaded and facility_name:
                    try:
                        result = _parse_reviews_cached(uploaded.getvalue(), _f["key"])
                    except Exception as e:
                        st.error(f"パースに失敗しました: {e}")
                        st.stop()

                    st.success(
                        f"解析: {len(result.reviews)} 件の口コミ "
                        f"（生 {result.n_raw} 行 / スキップ {result.n_skipped} 行）"
                    )
                    m1, m2, m3 = st.columns(3)
                    m1.metric("総合評点", result.general_rating or "-")
                    m2.metric("口コミ総数(施設)", result.total_reviews or "-")
                    m3.metric("カテゴリ", result.category or "-")

                    preview = pd.DataFrame([
                        {
                            "★": r.rating,
                            "日付": r.review_date[:10] if len(r.review_date) >= 10 else r.review_date,
                            "本文": (r.text[:60] + "…") if len(r.text) > 60 else r.text,
                            "サブスコア": ", ".join(f"{a}:{int(v)}" for a, v in r.subscores) or "-",
                        }
                        for r in result.reviews[:20]
                    ])
                    st.dataframe(preview, width="stretch", hide_index=True)

                    if st.button("💾 DBに保存", type="primary", key="csv_save"):
                        # 例外をそのまま投げないこと。
                        #   Streamlit Cloud は未捕捉の例外の本文を伏せるので
                        #   （"redacted to prevent data leaks"）、画面からは
                        #   何が起きたのか分からなくなる。口コミ本文は載せずに、
                        #   DB が返した理由だけを出す。
                        try:
                            fid = db.upsert_facility(
                                conn, facility_name, ftype=ftype,
                                category=result.category,
                                general_rating=result.general_rating,
                                total_reviews=result.total_reviews,
                            )
                            inserted, skipped = db.insert_reviews(
                                conn, fid, result.reviews)
                            n_axes = scoring.compute_and_store(conn, fid)
                            data.clear_list_caches()   # 件数の表示を即時に
                        except Exception as _e:
                            logger.exception("CSV import failed for %s", facility_name)
                            # Turso には**トランザクションが無い**（commit は
                            # 何もしない）。100文ずつ送っているので、途中で
                            # 落ちるとそこまでは入っている。「何も入っていない」
                            # と書くと嘘になる。
                            st.error(
                                f"保存できませんでした: {_save_reason(_e)}\n\n"
                                f"{len(result.reviews)} 件のうち、**途中まで"
                                f"入っている可能性があります**。原因を直して"
                                f"同じファイルをもう一度保存すれば、入って"
                                f"いるぶんは重複スキップされます。"
                            )
                        else:
                            st.success(
                                f"✅ 「{facility_name}」に {inserted} 件保存"
                                f"（重複スキップ {skipped} 件）"
                                + (f" / 定量スコア {n_axes} 軸を自動算出しました"
                                   if n_axes else "")
                            )
                            st.session_state.pop("csv_fac_confirm", None)
                elif uploaded and not facility_name:
                    st.warning("先に施設名を入力してください。")

            elif uploaded:
                col1, col2 = st.columns(2)
                with col1:
                    facility_name_input = st.text_input(
                        "施設名（手入力・必須）",
                        placeholder="例: 風の海",
                        key="csv_fac_input_manual",
                    )
                with col2:
                    ftype_label = st.radio(
                        "種別", list(config.FACILITY_TYPES.values()), horizontal=True
                    )
                ftype = next(k for k, v in config.FACILITY_TYPES.items() if v == ftype_label)
                facility_name = facility_name_input.strip()

                if facility_name:
                    try:
                        result = _parse_reviews_cached(uploaded.getvalue(), None)
                    except Exception as e:
                        st.error(f"パースに失敗しました: {e}")
                        st.stop()

                    st.success(
                        f"解析: {len(result.reviews)} 件の口コミ "
                        f"（生 {result.n_raw} 行 / スキップ {result.n_skipped} 行）"
                    )
                    preview = pd.DataFrame([
                        {
                            "★": r.rating,
                            "日付": r.review_date[:10] if len(r.review_date) >= 10 else r.review_date,
                            "本文": (r.text[:60] + "…") if len(r.text) > 60 else r.text,
                        }
                        for r in result.reviews[:20]
                    ])
                    st.dataframe(preview, width="stretch", hide_index=True)

                    if st.button("💾 DBに保存", type="primary", key="csv_save_manual"):
                        fid = db.upsert_facility(
                            conn, facility_name, ftype=ftype,
                            category=result.category,
                            general_rating=result.general_rating,
                            total_reviews=result.total_reviews,
                        )
                        inserted, skipped = db.insert_reviews(conn, fid, result.reviews)
                        n_axes = scoring.compute_and_store(conn, fid)
                        data.clear_list_caches()       # 件数の表示を即時に
                        st.success(
                            f"✅ 「{facility_name}」に {inserted} 件保存"
                            f"（重複スキップ {skipped} 件）"
                            + (f" / 定量スコア {n_axes} 軸を自動算出しました" if n_axes else "")
                        )

        # ── Excel tab ───────────────────────────────────────────────────── #
        with tab_excel:
            st.caption("既存の定量化指標 Excel を投げ込み → 列を確認して保存。")
            uploaded_xl = st.file_uploader(
                "スコア Excel / CSV", type=["xlsx", "xls", "csv"], key="xl_upload"
            )
            if uploaded_xl:
                try:
                    df = score_excel.read_table(uploaded_xl, filename=uploaded_xl.name)
                except Exception as e:
                    st.error(f"読み込みに失敗しました: {e}")
                    st.stop()

                st.subheader("プレビュー")
                st.dataframe(df.head(20), width="stretch")

                guess = score_excel.guess_columns(df)
                if guess.layout == "long":
                    st.info("縦持ち（施設・指標・値）の形式と判定しました。")

                cols = list(df.columns)
                name_col = st.selectbox(
                    "施設名の列", cols,
                    index=cols.index(guess.name_col) if guess.name_col in cols else 0,
                )
                if guess.layout == "long":
                    axis_col = st.selectbox(
                        "指標名の列", cols,
                        index=cols.index(guess.long_axis_col) if guess.long_axis_col in cols else 0,
                    )
                    value_col = st.selectbox(
                        "値の列", cols,
                        index=cols.index(guess.long_value_col) if guess.long_value_col in cols else 0,
                    )
                    scores = score_excel.extract_scores_long(df, name_col, axis_col, value_col)
                else:
                    axis_cols = st.multiselect(
                        "スコア指標の列",
                        [c for c in cols if c != name_col],
                        default=[c for c in guess.numeric_cols if c != name_col],
                    )
                    scores = score_excel.extract_scores_wide(df, name_col, axis_cols)

                scale = st.number_input(
                    "スケール", min_value=1.0,
                    value=float(guess.suggested_scale or 5.0), step=1.0,
                )

                if scores:
                    st.subheader("保存される内容")
                    st.dataframe(
                        pd.DataFrame(scores).T.rename_axis("施設名").reset_index(),
                        width="stretch", hide_index=True,
                    )
                    if st.button("💾 スコアをDBに保存", type="primary", key="xl_save"):
                        total = 0
                        for fname, axes in scores.items():
                            fid = db.upsert_facility(conn, fname)
                            total += db.upsert_scores(conn, fid, axes, scale=scale)
                        st.success(
                            f"✅ {len(scores)} 施設 / {total} 指標を保存しました。"
                        )
                else:
                    st.warning("数値の指標列が見つかりません。列マッピングを確認してください。")

    # ══════════════════════════════════════════════════════════════════════ #
    # トピックスコア（独自指標）
    # ══════════════════════════════════════════════════════════════════════ #
    elif _page == "topic":
        _html('<div class="vb-step">独自指標</div>'
            '<h1 class="vb-h1">感情・トピック統合スコア</h1>')
        st.caption(
            "口コミを文単位でポジ／ネガ評価し、トピック確率で重み付けした独自指標。"
            "各トピック（指標軸）ごとに「どれだけ語られ、どう評価されているか」を可視化します。"
        )

        _tnames = analysis.facility_names(conn)
        if not _tnames:
            st.info("施設データがありません。")
            st.stop()

        _tt = st.selectbox(
            "対象施設", _tnames,
            index=_tnames.index(st.session_state["analysis_target"])
            if st.session_state.get("analysis_target") in _tnames else 0,
            key="topic_fac",
        )
        st.session_state["analysis_target"] = _tt

        with st.spinner("感情・トピック統合スコアを算出中…"):
            _tres = topic_score.analyze_facility(conn, _tt)

        if _tres.empty:
            st.warning("トピックスコアの算出には本文付きの口コミが必要です。")
        else:
            _c1, _c2, _c3, _c4 = st.columns(4)
            _c1.metric("総合感情スコア", f"{_tres.weighted_sentiment_100:.0f} / 100")
            _c2.metric("分析文数", f"{_tres.n_sentences} 文")
            _c3.metric("レビュー数", f"{_tres.n_reviews} 件")
            _best = _tres.sorted_by_sentiment()[0] if _tres.topics else None
            _c4.metric("最高評価の観点", _best.name if _best else "-")

            _tsent = _tres.sentiment_by_topic()
            _tnames = [t for t in topic_score.TOPIC_ORDER if t in _tsent]
            st.plotly_chart(
                charts.topic_matrix_bar(
                    _tnames, [_tsent[t] for t in _tnames],
                    overall_value=_tres.weighted_sentiment_100,
                ),
                width="stretch", key="adm_ts_bar",
            )

            _cl, _cr = st.columns([3, 2])
            with _cl:
                st.markdown("**トピック別の詳細**")
                _df = pd.DataFrame([
                    {
                        "トピック（指標軸）": t.name,
                        "感情スコア": round(t.sentiment_100, 1),
                        "言及度(%)": round(t.salience_pct, 1),
                        "統合スコア": round(t.avg_score, 4),
                        "重み": round(t.weight, 3),
                    }
                    for t in _tres.sorted_by_sentiment()
                ])
                st.dataframe(_df, width="stretch", hide_index=True)
            with _cr:
                st.markdown("**言及度（話題の量）**")
                st.plotly_chart(
                    charts.topic_salience_bar(_tres), width="stretch", key="adm_ts_sal"
                )

            st.caption(
                f"モデル全体スコア Σ(avg×重み) = {_tres.overall_100} / 100 ・ "
                f"バックエンド: {_tres.backend}（軽量: TF-IDFコサイン / SBERT任意）"
            )
            with st.expander("この指標について（算出モデル）", expanded=False):
                st.markdown(
                    "- **感情値**: 各文をキーワード辞書でポジ／中立／ネガ評価 → "
                    "温度スケーリング（T=0.7）→ 非線形補正（α=0.7）→ 0〜1 に正規化\n"
                    "- **トピック確率**: 文とトピック説明の類似度を z-score → 適応温度 → "
                    "softmax → Top-kブースト\n"
                    "- **統合スコア**: 文×トピック = 感情値 × トピック確率 を、"
                    "レビュー→トピック→全体へ集計\n"
                    "- **感情スコア(表示)**: 各トピックを語るときの平均感情（50=中立）"
                )

    # ══════════════════════════════════════════════════════════════════════ #
    # 強み・弱み分析
    # ══════════════════════════════════════════════════════════════════════ #
    elif _page == "score":
        _html('<div class="vb-step">詳細分析</div>'
            '<h1 class="vb-h1">強み・弱み分析</h1>')

        mat = analysis.score_matrix(conn)
        if mat.empty:
            mat = analysis.google_matrix(conn)

        if mat.empty:
            st.info("スコアデータがありません。「施設と口コミ → CSV・Excel 取り込み」でExcelを登録してください。")
            st.stop()

        all_names = list(mat.index)
        target_name = st.selectbox(
            "対象施設", all_names,
            index=all_names.index(st.session_state["analysis_target"])
            if st.session_state.get("analysis_target") in all_names else 0,
        )
        st.session_state["analysis_target"] = target_name

        with st.expander("全施設スコア一覧（ヒートマップ）", expanded=False):
            st.plotly_chart(charts.score_heatmap(mat), width="stretch")

        st.divider()
        tab_a, tab_b, tab_c = st.tabs(
            ["A　比較施設の平均", "B　全体（DB内）の平均", "C　特定施設1つ"]
        )

        def _render(result: analysis.ComparisonResult | None, key: str) -> None:
            if result is None:
                st.warning("比較できるデータが不足しています。")
                return
            strengths, weaknesses = analysis.top_n(result.diff, n=5)
            col_l, col_r = st.columns(2)
            with col_l:
                st.subheader("レーダーチャート")
                st.plotly_chart(
                    charts.radar(result.target, result.baseline,
                                 result.target_label, result.baseline_label),
                    width="stretch", key=f"radar_{key}",
                )
            with col_r:
                st.subheader("差分バーチャート")
                st.plotly_chart(
                    charts.diff_bar(result.diff, result.target_label, result.baseline_label),
                    width="stretch", key=f"bar_{key}",
                )
            c1, c2 = st.columns(2)
            with c1:
                st.markdown("**💪 強み TOP5**")
                if not strengths.empty:
                    st.dataframe(strengths, width="stretch", hide_index=True)
                else:
                    st.caption("なし")
            with c2:
                st.markdown("**⚠️ 弱み TOP5**")
                if not weaknesses.empty:
                    st.dataframe(weaknesses, width="stretch", hide_index=True)
                else:
                    st.caption("なし")
            with st.expander("数値詳細", expanded=False):
                detail = pd.DataFrame({
                    "対象": result.target.round(1),
                    "比較基準": result.baseline.round(1),
                    "差": result.diff.round(1),
                })
                detail.index.name = "指標"
                st.dataframe(detail, width="stretch")

        with tab_a:
            st.caption("対象施設 vs 比較施設（「比較施設」として登録した施設）の平均")
            _render(analysis.build_comparison(conn, target_name, "comparison_avg"), "a")
        with tab_b:
            st.caption("対象施設 vs DB内の全施設平均（対象除く）")
            _render(analysis.build_comparison(conn, target_name, "all_avg"), "b")
        with tab_c:
            st.caption("対象施設 vs 特定の1施設")
            others = [n for n in all_names if n != target_name]
            if not others:
                st.warning("比較できる他の施設がありません。")
            else:
                specific = st.selectbox("比較する施設", others, key="spec")
                _render(
                    analysis.build_comparison(conn, target_name, "specific",
                                              specific_name=specific), "c"
                )

    # ══════════════════════════════════════════════════════════════════════ #
    # テキスト分析 & インサイト
    # ══════════════════════════════════════════════════════════════════════ #
    elif _page == "text":
        _html('<div class="vb-step">詳細分析</div>'
            '<h1 class="vb-h1">テキスト分析 & インサイト</h1>')

        all_names = analysis.facility_names(conn)
        if not all_names:
            st.info("施設データがありません。")
            st.stop()

        target_name = st.selectbox(
            "対象施設", all_names,
            index=all_names.index(st.session_state["analysis_target"])
            if st.session_state.get("analysis_target") in all_names else 0,
            key="text_fac",
        )
        st.session_state["analysis_target"] = target_name

        st.subheader("テキスト分析")
        with st.spinner("形態素解析 + TF-IDF 実行中…"):
            profile = text_analysis.build_profile(conn, target_name, top_n=20)

        if profile.empty:
            st.warning("口コミテキストがありません。")
        else:
            st.caption(f"分析対象: {profile.n_reviews} 件")
            col1, col2 = st.columns(2)
            with col1:
                st.markdown("**TF-IDF キーワード TOP20**")
                if not profile.tfidf_keywords.empty:
                    fig = px.bar(
                        profile.tfidf_keywords.head(20), x="スコア", y="単語",
                        orientation="h", color="スコア",
                        color_continuous_scale=[[0, "#D9E8F0"], [1, ACCENT]],
                        height=500,
                    )
                    fig.update_layout(
                        yaxis=dict(autorange="reversed"),
                        coloraxis_showscale=False,
                        margin=dict(t=10, b=10),
                        plot_bgcolor="#F7F7F4",
                        paper_bgcolor="#F7F7F4",
                    )
                    st.plotly_chart(fig, width="stretch")
            with col2:
                st.markdown("**頻出フレーズ（バイグラム）**")
                if not profile.bigrams.empty:
                    fig2 = px.bar(
                        profile.bigrams.head(20), x="件数", y="フレーズ",
                        orientation="h", color="件数",
                        color_continuous_scale=[[0, "#D5EBE2"], [1, "#4F8A6B"]],
                        height=500,
                    )
                    fig2.update_layout(
                        yaxis=dict(autorange="reversed"),
                        coloraxis_showscale=False,
                        margin=dict(t=10, b=10),
                        plot_bgcolor="#F7F7F4",
                        paper_bgcolor="#F7F7F4",
                    )
                    st.plotly_chart(fig2, width="stretch")
                else:
                    st.info("フレーズ抽出には口コミ件数がもう少し必要です。")

            with st.expander("トライグラム TOP20", expanded=False):
                if not profile.trigrams.empty:
                    st.dataframe(profile.trigrams, width="stretch", hide_index=True)
                else:
                    st.info("なし")

            with st.expander("代表口コミ", expanded=False):
                c1, c2 = st.columns(2)
                with c1:
                    st.markdown("**高評価 TOP3**")
                    for i, r in enumerate(profile.high_rated, 1):
                        st.text_area(f"{i}", r, height=120, key=f"hi_{i}", disabled=True)
                with c2:
                    st.markdown("**低評価 TOP3**")
                    if not profile.low_rated:
                        st.caption("低評価（3★以下）なし")
                    for i, r in enumerate(profile.low_rated, 1):
                        st.text_area(f"{i}", r, height=120, key=f"lo_{i}", disabled=True)

        st.divider()
        st.subheader("LLMインサイト")

        comp_res = (
            analysis.build_comparison(conn, target_name, "comparison_avg")
            or analysis.build_comparison(conn, target_name, "all_avg")
        )
        if comp_res:
            st.caption(f"スコア比較軸: {comp_res.baseline_label}")

        api_key = llm.get_api_key()
        if not api_key:
            st.info("Gemini API キー未設定。aistudio.google.com で無料取得できます。")
            api_key = st.text_input("Gemini API キー（セッション限り）", type="password")

        if not profile.empty:
            if st.button("✨ インサイトを生成する", type="primary", disabled=not api_key):
                kw = profile.tfidf_keywords["単語"].tolist()
                bi = (
                    profile.bigrams["フレーズ"].tolist()
                    if not profile.bigrams.empty else []
                )
                prompt = llm.build_prompt(
                    target_name,
                    comp_res.diff if comp_res else None,
                    kw, bi, profile.high_rated, profile.low_rated,
                )
                with st.spinner("Gemini が分析中…"):
                    result = llm.generate_insights(prompt, api_key)

                if result.error:
                    st.error(result.error)
                else:
                    st.session_state["insights"] = result
                    st.session_state["insights_facility"] = target_name
                    st.success("インサイト生成完了")
                    st.markdown(f"### まとめ\n{result.summary}")
                    c1, c2 = st.columns(2)
                    with c1:
                        st.markdown("**💪 強み**")
                        for item in result.strengths:
                            st.markdown(f"- {item}")
                    with c2:
                        st.markdown("**⚠️ 弱み**")
                        for item in result.weaknesses:
                            st.markdown(f"- {item}")
                    st.markdown("**💡 示唆**")
                    for item in result.implications:
                        st.markdown(f"- {item}")
                    st.markdown("**🔧 改善提案**")
                    for item in result.improvements:
                        st.markdown(f"- {item}")

    # ══════════════════════════════════════════════════════════════════════ #
    # レポート出力
    # ══════════════════════════════════════════════════════════════════════ #
    elif _page == "report":
        _html('<div class="vb-step">詳細分析</div>'
            '<h1 class="vb-h1">レポート出力 (PPTX)</h1>')
        st.caption("分析結果を PowerPoint にまとめてダウンロードします。")

        all_names = analysis.facility_names(conn)
        if not all_names:
            st.info("施設データがありません。")
            st.stop()

        col1, col2 = st.columns(2)
        with col1:
            target_name = st.selectbox(
                "対象施設", all_names,
                index=all_names.index(st.session_state["analysis_target"])
                if st.session_state.get("analysis_target") in all_names else 0,
                key="rep_fac",
            )
        with col2:
            axis_label = st.radio(
                "比較基準", ["比較施設の平均", "全体（DB内）の平均"], horizontal=True
            )
        axis = "comparison_avg" if axis_label == "比較施設の平均" else "all_avg"

        insights = None
        if st.session_state.get("insights_facility") == target_name:
            insights = st.session_state.get("insights")
            st.success("生成済みインサイトをレポートに含めます。")
        else:
            st.info("「💬 テキスト分析」でインサイトを生成するとレポートに反映されます。")

        if st.button("📑 レポート(PPTX)を生成", type="primary"):
            with st.spinner("スライドを生成中…"):
                tmp = Path(tempfile.mkdtemp()) / f"VoiceBaum_{target_name}.pptx"
                report.build_report(conn, target_name, axis=axis, insights=insights, output_path=tmp)
            with open(tmp, "rb") as f:
                st.download_button(
                    "⬇️ ダウンロード", data=f.read(),
                    file_name=tmp.name,
                    mime="application/vnd.openxmlformats-officedocument.presentationml.presentation",
                    type="primary",
                )
            st.success("生成完了。上のボタンからダウンロードしてください。")

    # ══════════════════════════════════════════════════════════════════════ #
    # CSVプロファイラ
    # ══════════════════════════════════════════════════════════════════════ #
    elif _page == "warmup":
        _html('<div class="vb-step">運用</div>')
        _html('<h1 class="vb-h1">分析の事前計算</h1>')
        _html('<p class="vb-sub">分析で使う重い計算をここで済ませておきます。'
            "利用者が分析を実行したときに待たされなくなります。"
            "一度に全部やると途中で切られることがあるので、数施設ずつ進めます。"
            "途中でやめても、進んだぶんは残ります。</p>")

        # 下ごしらえ（2026-12-07）：言語判定 → 和訳 → 施設ごとのスコア。
        #   取り込み時と毎晩の同期でも走る（src/precompute.py）。ここは手動で
        #   今すぐ進めたいとき用。1回の実行を短く切って、自動で続ける。
        from src import translate as _tr  # noqa: PLC0415
        _gkey = llm.get_api_key()
        # 数字は1分覚える（口コミ全件を数える問い合わせが4回走っていた）
        _unmarked, _tr_n, _tr_chars, _todo, _n_fac = data.warmup_status()
        # 本文は読まずに件数と文字数だけ数える（3万件の本文を毎回運んでいて重かった）
        _tr_rows = range(_tr_n)                 # 件数として使う
        _tr_est = _tr.estimate_cost_from(_tr_n, _tr_chars)
        # 全施設の和訳は既定でしない（2026-12-07：本番で 32,522件・約2,000円・
        #   無料枠なら数日）。和訳が要るのは資料に出す施設だけで、それは分析時と
        #   取り込み時に自動で訳す。ここで訳すのは明示的に選んだときだけ。
        _tr_on = st.checkbox("全施設の和訳も行う（課金されます）", value=False,
                             key="warmup_translate", disabled=not _gkey)
        _tr_wait = len(_tr_rows) if (_gkey and _tr_on) else 0
        _done_fac = _n_fac - len(_todo)

        _w1, _w2, _w3, _w4 = st.columns(4)
        _w1.metric("言語判定待ち", f"{_unmarked:,} 件")
        _w2.metric("和訳待ち", f"{len(_tr_rows):,} 件",
                   help="言語判定が済んだ口コミのうち、日本語以外でまだ訳していないもの")
        _w3.metric("スコア計算済み", f"{_done_fac} / {_n_fac} 施設")
        _w4.metric("残り", f"{len(_todo)} 施設")

        if _n_fac:
            st.progress(_done_fac / _n_fac)
        if _tr_rows:
            st.caption(
                f"和訳の見込み費用：約 {_tr_est['jpy']:,.0f} 円"
                f"（{_tr_est['n']:,} 件・呼び出し {_tr_est['calls']:,} 回・"
                f"入力 {_tr_est['tokens_in']:,} / 出力 {_tr_est['tokens_out']:,} トークン）。"
                "単価は gemini-2.5-flash の 2026-10 時点の掲載値・1ドル150円で計算。"
                "無料枠のうちは0円（上限に当たると待ちが入る）。訳は保存され、二度は課金しません。"
                + ("" if not _unmarked else " ※言語判定が済むと件数が増えることがあります。"))
        if not _gkey:
            st.caption("Gemini のキーが無いので和訳は飛ばします（言語判定とスコアだけ）。")

        if not _todo and not _unmarked and not _tr_wait:
            st.success("✅ 事前計算は完了しています。分析はキャッシュから即座に返ります。")
        else:
            st.info(
                "**何をするか（この順に進みます）**\n\n"
                "1. 口コミの言語判定（通信なし・すぐ終わる）\n"
                "2. 日本語以外の和訳（Gemini・400件ずつ）。訳が入った施設はスコアを作り直す\n"
                "3. 施設ごとの感情スコアを計算してDBに保存\n\n"
                "分析のスコアの基準（較正）はここで保存した全施設のスコアを使います。"
            )

            _c1, _c2 = st.columns([1, 2])
            with _c1:
                _size = st.number_input(
                    "1回に処理する施設数", min_value=1, max_value=50,
                    value=warmup.DEFAULT_BATCH, step=1, key="warmup_batch",
                    help="途中で切られるようなら小さくしてください。",
                )
            with _c2:
                _auto = st.checkbox(
                    "終わるまで自動で続ける", value=True, key="warmup_auto",
                    help="1バッチごとに画面を描き直しながら進みます。"
                         "ページを離れれば止まり、進んだぶんは残ります。",
                )

            _b1, _b2 = st.columns(2)
            _go = _b1.button(
                ("⚡ 言語判定を実行" if _unmarked else
                 f"⚡ 次の {min(400, _tr_wait)} 件を和訳" if _tr_wait else
                 f"⚡ 次の {min(int(_size), len(_todo))} 施設を計算"),
                type="primary", width="stretch", key="warmup_run",
            )
            if _b2.button("⏹ 自動継続を止める", width="stretch",
                          key="warmup_stop"):
                st.session_state["warmup_auto"] = False
                st.rerun()

            if _go or (_auto and st.session_state.get("_warmup_running")):
                st.session_state["_warmup_running"] = True
                _log = st.session_state.setdefault("_warmup_log", [])
                if _unmarked:
                    with st.spinner(f"言語判定中（{_unmarked:,} 件）…"):
                        _n = _tr.mark_languages(conn)
                    _log.append(f"言語判定 {_n:,} 件")
                    data.warmup_status.clear()      # 覚えている数字を捨てて数え直す
                    st.rerun()
                if _tr_wait:
                    _bar = st.progress(0.0, text="和訳中…")
                    _r = _tr.run(conn, _gkey, limit=400,
                                 progress_cb=lambda i, n: _bar.progress(
                                     i / max(n, 1), text=f"和訳中 {i}/{n} 件"))
                    from src import precompute as _pc  # noqa: PLC0415
                    _inv = _pc.invalidate_scores(conn, _r.facility_ids)
                    _bar.empty()
                    _log.append(f"和訳 {_r.translated:,} 件（失敗 {_r.failed:,}）・"
                                f"スコアを作り直す施設 {_inv}")
                    if _r.error:
                        st.warning(f"和訳で失敗がありました：{_r.error}")
                    data.warmup_status.clear()
                    if not _r.translated:
                        st.session_state["_warmup_running"] = False
                        st.error("和訳が1件も進みませんでした。自動継続を止めました。")
                        st.stop()
                    st.rerun()
                _batch = warmup.next_batch(_todo, int(_size))
                _bar = st.progress(0.0, text="準備中…")
                text_analysis.load_token_cache(conn)

                def _tick(i, n, name):
                    _bar.progress(i / max(n, 1), text=f"{i}/{n} 施設: {name}")

                _res = warmup.run_batch(conn, _batch, on_progress=_tick)
                _bar.empty()
                data.clear_list_caches()
                data.topic_matrix_cached.clear()

                _log.append(
                    f"{len(_res.computed)} 施設を計算"
                    + (f"・{len(_res.skipped)} 施設は本文なし" if _res.skipped else "")
                    + (f"・{len(_res.failed)} 施設が失敗" if _res.failed else "")
                    + f"・形態素解析 {_res.tokens_saved:,} 件を保存"
                )
                for _nm, _why in _res.failed:
                    st.warning(f"「{_nm}」は失敗しました（次回また試されます）: {_why}")

                # 「計算できたか」ではなく「DBに書けたか」で判定する。
                # 書けていないのに続けると、同じ施設を永久に計算し直す。
                if not _res.advanced:
                    st.session_state["_warmup_running"] = False
                    st.error(
                        "このバッチで残りが減りませんでした。DBへの書き込みが"
                        "できていない可能性があります。自動継続を止めました。"
                    )
                elif _auto and len(_todo) > len(_batch):
                    st.rerun()
                else:
                    st.session_state["_warmup_running"] = False
                    st.rerun()

        if st.session_state.get("_warmup_log"):
            with st.expander("実行ログ", expanded=False):
                for _line in st.session_state["_warmup_log"][-20:]:
                    st.caption(_line)

        st.divider()
        st.caption(
            "実測（46施設・6,083件・ローカル）: 事前計算なしの初回が約45秒、"
            "事前計算済みなら約2秒。Streamlit Cloud は CPU が絞られるため"
            "差はさらに大きくなります。"
        )

    # ── NMSI（来場体験の満足度指標）──────────────────────────────────── #
    #    **課金する計算はここだけ**に置く。分析画面は未ログインで開けるので、
    #    あちらから LLM 呼び出しが飛ぶ導線は作らない。レポート側は保存済みの
    #    結果を読むだけにする（src/slides.py）。
    elif _page == "nmsi":
        from src.nmsi import run as nmsi_run  # noqa: PLC0415

        _html('<div class="vb-step">STEP 5 — 体験満足度</div>')
        _html('<h1 class="vb-h1">NMSI を計算する</h1>')
        _html(
            '<p class="vb-sub">来場体験を7フェーズ（来訪前／到着／展示／体験／'
            'ショー交流／飲食物販／退出振り返り）に分けて、口コミの文ごとの感情から'
            f'満足度を 0〜100 で出します。{_n_topics()}観点スコアとは'
            '<b>別の指標</b>で、同じ5点満点ではないため直接は比べられません。</p>'
        )

        _names = analysis.facility_names(conn)
        if not _names:
            st.info("施設がまだありません。先に「施設と口コミ → CSV・Excel 取り込み」から登録してください。")
        else:
            _key_set = bool(nmsi_run.api_key())
            if not _key_set:
                st.warning(
                    "OPENAI_API_KEY が未設定です。計算はできませんが、"
                    "保存済みの結果は下に表示されます。"
                )

            _sel = st.selectbox("施設", _names, key="nmsi_facility")
            _plan = nmsi_run.plan(conn, _sel)

            _c1, _c2, _c3, _c4 = st.columns(4)
            _c1.metric("口コミ（本文あり）", f"{_plan.n_reviews:,} 件")
            _c2.metric("文", f"{_plan.n_sentences:,}")
            _c3.metric("LLM 呼び出し", f"{_plan.llm_calls:,} 回")
            _c4.metric("モデル", _plan.model)

            _hit = nmsi_run.get_result(conn, _sel)
            if _hit:
                _html("<div style='height:10px'></div>")
                _html(
                    '<div style="border:1.5px solid #E8386A;border-radius:12px;'
                    'padding:18px 22px;background:#fff;">'
                    '<div style="font-size:12px;font-weight:800;letter-spacing:.06em;'
                    'color:#6B7280;">NMSI</div>'
                    f'<div style="font-size:44px;font-weight:800;color:#E8386A;'
                    f'line-height:1.1;">{_hit["nmsi"]:.1f}'
                    '<span style="font-size:16px;color:#9AA0AE;"> / 100</span></div>'
                    f'<div style="font-size:15px;font-weight:700;color:#1B2333;">'
                    f'{escape(str(_hit["interpretation"]))}</div>'
                    f'<div style="font-size:12px;color:#9AA0AE;margin-top:6px;">'
                    f'{_hit["n_sentences"]:,} 文 ／ LLM {_hit["llm_calls"]:,} 回 ／ '
                    f'{escape(str(_hit["created_at"]))} に計算</div></div>'
                )
                _phases = _hit.get("phases") or []
                if _phases:
                    st.dataframe(
                        pd.DataFrame(_phases)[
                            ["フェーズ", "重み", "E_i", "ポジティブ", "文数"]
                        ].round(3),
                        width="stretch", hide_index=True,
                    )
                with st.expander("内訳（補正値）"):
                    st.json(_hit.get("summary") or {})
            else:
                st.info("この施設はまだ計算していません。")

            _html("<div style='height:8px'></div>")
            # 鍵が無い件は上の警告で一度言っている。ここで繰り返さない。
            if _plan.n_sentences == 0:
                st.error(_plan.reason or "実行できません。")
            elif not _key_set:
                pass
            else:
                _label = ("再計算する（保存済みを捨てる）" if _hit
                          else f"NMSI を計算する（LLM {_plan.llm_calls:,} 回）")
                _disabled = not _key_set or _plan.n_sentences == 0
                if st.button(_label, type="primary", width="stretch",
                             key="nmsi_run", disabled=_disabled):
                    _bar = st.progress(0.0, text="準備中…")

                    def _tick(stage, done, total):
                        _bar.progress(done / max(total, 1),
                                      text=f"{stage} {done}/{total}")

                    try:
                        _res = nmsi_run.analyze(conn, _sel, force=bool(_hit),
                                                progress_cb=_tick)
                        data.has_nmsi.clear()          # レポート枚数の表示を即時に
                        _bar.empty()
                        st.success(
                            f"NMSI {_res['nmsi']:.1f} — {_res['interpretation']}"
                        )
                        st.rerun()
                    except Exception as _e:  # 失敗しても画面は保つ
                        _bar.empty()
                        st.error(f"計算に失敗しました: {_e}")

            st.caption(
                "結果は口コミ件数とモデルを鍵に保存され、口コミが増えるか"
                "モデルを変えるまで再計算しません。レポート側は保存済みの結果を"
                "読むだけなので、閲覧では課金されません。"
            )

    # ── 各ページの要約（LLM生成）─────────────────────────────────── #
    #    NMSI と同じ線。**課金する生成はここだけ**で、レポート側は
    #    保存済みを読むだけ。描画から LLM が飛ぶ経路は作らない。
    elif _page == "summary":
        from src import preview as _preview  # noqa: PLC0415
        from src import slide_summary as _ss  # noqa: PLC0415

        # render() 内の別の分岐が `preview` を DataFrame に再代入しているため、
        # モジュールの `preview` は関数全体でローカル扱いになり、ここから
        # 参照すると UnboundLocalError になる。別名で入れ直す。

        _html('<div class="vb-step">STEP 6 — レポートの要約</div>')
        _html('<h1 class="vb-h1">各ページの要点を作る</h1>')
        _html(
            '<p class="vb-sub">レポートの各ページが「何を示しているか」を'
            f'{escape(_ss.model_name())} に書かせて保存します。'
            'レポート側は保存済みを読むだけなので、閲覧では課金されません。'
            '元になった数字が変わると自動で作り直しの対象になります。</p>'
        )

        _names = analysis.facility_names(conn)
        if not _names:
            st.info("施設がまだありません。")
        else:
            _lk = llm.get_api_key()
            if not _lk:
                st.warning(
                    "Gemini の API キーが未設定です。"
                    "「設定 → 連携設定」で設定すると生成できます。"
                )
            _sel = st.selectbox("施設", _names, key="sum_facility")

            # 生成済みの一覧は DB を直接引く。**バンドルを組み立てない**。
            #   build_bundle は全施設のトピック行列を要求するので、ページを
            #   開いただけで数十秒かかる（46施設・32,497件で実測）。
            #   組み立てるのは押したときだけにする。
            _rows = conn.execute(
                "SELECT s.slide, s.headline, s.body FROM slide_summary s "
                "JOIN facility f ON f.id = s.facility_id "
                "WHERE f.name = ? AND s.model = ?",
                (_sel, _ss.model_name()),
            ).fetchall()
            _have = {}
            for _r in _rows:
                _g = (lambda k, i: _r[k] if not isinstance(_r, tuple) else _r[i])
                _have[_g("slide", 0)] = {"headline": _g("headline", 1),
                                         "body": _g("body", 2)}

            if True:
                _all = list(_ss.SLIDE_TITLES)
                _c1, _c2, _c3 = st.columns(3)
                _c1.metric("対象ページ", f"{len(_all)}")
                _c2.metric("生成済み", f"{len(_have)}")
                _c3.metric("未生成", f"{max(0, len(_all) - len(_have)):,}")

                _todo = [n for n in _all if n not in _have]
                if st.button(
                    (f"未生成 {len(_todo)} ページを作る" if _todo
                     else "すべて作り直す"),
                    type="primary", width="stretch", key="sum_run",
                    disabled=not _lk,
                ):
                    _bar = st.progress(0.0, text="分析データを組み立て中…")

                    def _tick(i, n, slide):
                        _bar.progress(i / max(n, 1),
                                      text=f"{i}/{n} {_ss.SLIDE_TITLES.get(slide, slide)}")

                    try:
                        _ts = data.topic_matrix_cached(data.topic_sig())
                        _bundle_for_sum = _preview.build_bundle(
                            conn, _sel, _ts, None, None)
                    except Exception as _e:
                        _bar.empty()
                        st.error(f"分析データを組み立てられません: {_e}")
                        st.stop()

                    _res = _ss.build_all(
                        conn, _sel, _bundle_for_sum, _lk,
                        slides=(_todo or None), force=not _todo,
                        progress_cb=_tick)
                    _bar.empty()
                    st.success(
                        f"生成 {_res['created']} / 既存 {_res['cached']}"
                        + (f" / 失敗 {len(_res['failed'])}"
                           if _res["failed"] else "")
                    )
                    for _sl, _why in _res["failed"][:5]:
                        st.warning(f"{_ss.SLIDE_TITLES.get(_sl, _sl)}: {_why}")
                    st.rerun()

                if _have:
                    st.dataframe(
                        pd.DataFrame([
                            {"ページ": _ss.SLIDE_TITLES.get(n, n),
                             "見出し": v.get("headline", ""),
                             "本文": v.get("body", "")}
                            for n, v in _have.items()
                        ]),
                        width="stretch", hide_index=True,
                    )

            st.caption(
                f"1施設あたり {len(_ss.SLIDE_TITLES)} 回の呼び出し。"
                "入力は各ページが示している数字だけ（HTMLは送りません）。"
            )

    elif _page == "dummy":
        _html('<div class="vb-step">検証</div>')
        _html('<h1 class="vb-h1">ダミーデータ</h1>')
        _html('<p class="vb-sub">分析が意図どおり動いているかを確かめるための'
            'ダミー施設を投入します。施設ごとに「正解の強み・弱み」を決めて'
            'から、その通りの口コミを生成しているので、分析結果が正解を'
            "再現できるかで判定できます。</p>")

        _n_fac = len(dummy_data.FACILITIES)
        _n_rev = sum(f["n"] for f in dummy_data.FACILITIES)
        _existing = [
            r["name"] for r in conn.execute(
                "SELECT name FROM facility WHERE name IN ({})".format(
                    ",".join("?" * _n_fac)),
                dummy_data.facility_names(),
            ).fetchall()
        ]

        st.info(
            f"投入するのは **{_n_fac}施設 / 口コミ {_n_rev:,}件** です。\n\n"
            f"- 対象: {dummy_data.target_name()}\n"
            f"- 指定競合: {'、'.join(dummy_data.peer_names())}\n"
            "- 市場施設01〜06（市場比較とスコア較正の母集団）\n\n"
            "既存のデータには触れません。投入したぶんだけを後から削除できます。"
        )
        if _existing:
            st.success(f"✅ 投入済み（{len(_existing)} 施設）")

        _d1, _d2 = st.columns(2)
        with _d1:
            if st.button("🧪 ダミーデータを投入", type="primary", width="stretch",
                         key="dummy_build"):
                with st.spinner("生成中…"):
                    dummy_data.build(conn)
                data.clear_list_caches()
                data.topic_matrix_cached.clear()
                st.success(f"{_n_fac}施設・{_n_rev:,}件を投入しました。")
                st.rerun()
        with _d2:
            if st.button("🗑️ ダミーデータを削除", width="stretch",
                         disabled=not _existing, key="dummy_remove"):
                _removed = dummy_data.remove(conn)
                data.clear_list_caches()
                data.topic_matrix_cached.clear()
                st.success(f"{_removed} 施設を削除しました。")
                st.rerun()

        st.divider()
        st.markdown("#### 答え合わせ")
        st.caption(
            "分析を実行して、仕込んだ強み・弱み・出来事が検出できるかを確かめます。"
        )
        if st.button("🔍 分析して答え合わせ", width="stretch",
                     disabled=not _existing, key="dummy_verify"):
            with st.spinner("分析中…（全施設を解析するので少し時間がかかります）"):
                _r = dummy_data.verify(conn)
            st.session_state["dummy_verify_result"] = _r

        _r = st.session_state.get("dummy_verify_result")
        if _r:
            if _r["ok"]:
                st.success("OK — 仕込んだ特徴を再現できています")
            else:
                st.error("NG — 再現できていません")

            _m1, _m2, _m3 = st.columns(3)
            _m1.metric("順位", f"{_r['rank']} / {_r['total']}")
            _m2.metric("総合スコア", f"{_r['overall5']:.2f}")
            _m3.metric("スコア較正", "有効" if _r["calibrated"] else "無効")

            st.markdown(
                f"**強み** 仕込み {len(_r['want_strong'])} 件中 "
                f"**{len(_r['hit_strong'])} 件**を検出"
            )
            st.caption(f"仕込んだ: {'、'.join(_r['want_strong'])}")
            st.caption(f"検出TOP5: {'、'.join(_r['got_strong'])}")

            st.markdown(
                f"**弱み** 仕込み {len(_r['want_weak'])} 件中 "
                f"**{len(_r['hit_weak'])} 件**を検出"
            )
            st.caption(f"仕込んだ: {'、'.join(_r['want_weak'])}")
            st.caption(f"検出TOP5: {'、'.join(_r['got_weak'])}")

            st.markdown(
                f"**変化点** {_r['event_month']} に評価を下げる出来事を仕込み → "
                + ("**検出できた**" if _r["event_detected"] else "**検出できず**")
            )
            st.caption(
                "検出: " + "、".join(f"{ym}（{d:+.2f}pt）"
                                   for ym, d in _r["change_points"])
            )

        st.divider()
        st.caption(
            "分析画面で「" + dummy_data.target_name() + "」を選び、"
            "指定競合比較で 競合A〜E を選ぶとレポートが見られます。"
        )

    elif _page == "profiler":
        _html('<div class="vb-step">ツール</div>'
            '<h1 class="vb-h1">CSVプロファイラ</h1>')
        st.caption(
            "CSVをアップロードするとデータ構造（列・型・統計・サンプル）を解析し、"
            "Claude に貼り付けられるプロンプトを生成します。"
        )

        _pf_upload = st.file_uploader(
            "CSV / TSV ファイル", type=["csv", "tsv", "txt"], key="pf_upload"
        )

        if _pf_upload:
            try:
                _pf_df = csv_profiler.load_df(_pf_upload)
                _pf_upload.seek(0)
            except Exception as _e:
                st.error(f"読み込みに失敗しました: {_e}")
                st.stop()

            st.success(f"読み込み完了: **{len(_pf_df)} 行 × {len(_pf_df.columns)} 列**")

            with st.expander("データプレビュー（先頭20行）", expanded=False):
                st.dataframe(_pf_df.head(20), width="stretch")

            _pf_question = st.text_area(
                "Claudeへの質問（省略可）",
                placeholder=(
                    "例: この口コミCSVの列構造を把握してください。\n"
                    "評価が空欄の行が多い理由と、テキスト分析に使える列を教えてください。"
                ),
                height=90,
                key="pf_question",
            )

            _pf_prompt = csv_profiler.build_claude_prompt(
                _pf_df,
                filename=getattr(_pf_upload, "name", ""),
                question=_pf_question,
            )

            st.subheader("Claude用プロンプト")
            st.caption(
                "以下のテキストをコピーして Claude（claude.ai など）に貼り付けてください。"
            )
            st.code(_pf_prompt, language="markdown")

    # ══════════════════════════════════════════════════════════════════════ #
    # KAIZODE連携（発注・状況確認・DB取り込み）※ログイン後のみ到達
    # ══════════════════════════════════════════════════════════════════════ #
    elif _page == "kaizode":
        _html('<div class="vb-step">連携</div>'
            '<h1 class="vb-h1">KAIZODE連携</h1>')
        st.caption(
            "KAIZODEにレビュー収集を発注し、解析完了分をDBへ取り込みます。"
            "レート制限（20リクエスト/分）には自動で対応します。"
        )

        # ── APIキーの解決（secrets/環境変数を推奨。無ければセッション限りの入力）─ #
        _kz_key = os.environ.get("KAIZODE_API_KEY", "")
        _key_src = "secrets/環境変数"
        if not _kz_key:
            try:
                _kz_key = st.secrets.get("KAIZODE_API_KEY", "")
            except Exception:
                _kz_key = ""
        if not _kz_key:
            _kz_key = st.session_state.get("kz_session_key", "")
            _key_src = "セッション入力"

        if not _kz_key:
            st.info(
                "KAIZODE APIキーが未設定です。恒久利用は secrets の `KAIZODE_API_KEY` を推奨。"
                "下で入力した場合は**このセッション限り**で使用し、DBやファイルには保存しません。"
            )
            _kz_in = st.text_input(
                "KAIZODE APIキー（セッション限り）", type="password", key="kz_key_input",
            )
            if st.button("このセッションで使用する", type="primary", key="kz_key_use"):
                if _kz_in.strip():
                    st.session_state["kz_session_key"] = _kz_in.strip()
                    st.rerun()
                else:
                    st.warning("APIキーを入力してください。")
            st.stop()

        _kc1, _kc2 = st.columns([3, 1])
        with _kc1:
            st.caption(f"🔑 APIキー: 設定済み（{_key_src}・末尾 …{_kz_key[-4:]}）")
        with _kc2:
            if _key_src == "セッション入力":
                if st.button("🔒 キーを破棄", key="kz_key_clear", width="stretch"):
                    st.session_state.pop("kz_session_key", None)
                    st.rerun()

        try:
            _kz_client = kaizode.KaizodeClient(api_key=_kz_key)
        except kaizode.KaizodeError as _e:
            st.error(str(_e))
            st.stop()

        # ── 上の段：数字を4つ（2026-12-11 見やすく作り直し）──────────────── #
        #   月間の上限での制限はやめた（2026-12-09）。上限の設定と KAIZODE の画面との
        #   突き合わせは「設定 → API の使用状況」に置く。
        if "kz_datasets" not in st.session_state:
            try:
                st.session_state["kz_datasets"] = _kz_client.list_datasets()
            except Exception as _e:
                st.session_state["kz_datasets"] = []
                st.error(f"KAIZODE への問い合わせに失敗しました：{_e}")
        _kz_all = st.session_state.get("kz_datasets") or []
        _m1, _m2, _m3, _m4 = st.columns(4)
        _m1.metric("今月の新規取得", f"{kaizode.get_monthly_usage(conn):,} 件",
                   help=f"アプリ経由で取り込んだ件数（{kaizode.current_month()}・UTC）")
        _m2.metric("データセット", f"{len(_kz_all):,}")
        _m3.metric("解析完了", f"{sum(1 for d in _kz_all if d.get('status') == kaizode.STATUS_DONE):,}")
        _m4.metric("進行中", f"{sum(1 for d in _kz_all if d.get('status') in (10, 20)):,}")

        tab_kst, tab_knew, tab_ksync = st.tabs(
            ["📋 収集状況", "🛒 収集を発注", "⬇️ DBへ取り込み"]
        )

        # ── 収集状況 ────────────────────────────────────────────────── #
        with tab_kst:
            _r1, _r2 = st.columns([1, 3])
            if _r1.button("🔄 最新の状況を取得", key="kz_refresh", width="stretch"):
                st.session_state.pop("kz_datasets", None)
                st.rerun()
            _show_test = _r2.checkbox("テスト用のデータセットも表示", value=False, key="kz_show_test",
                                      help="接続を確かめたときなどに作った「接続検証_…」"
                                           "「URL形式検証_…」のデータセット")
            _kz_dss = [d for d in _kz_all if _show_test or not _is_test_dataset(d)]
            if not _kz_all:
                st.info("データセットがまだありません。施設選択画面の「口コミを取得して分析する」"
                        "か、「🛒 収集を発注」から作成できます。")
            elif not _kz_dss:
                st.info("テスト用以外のデータセットはまだありません。")
            else:
                _db_counts = data.review_counts()
                _mark = {kaizode.STATUS_DONE: "✅ 解析完了", 10: "⏳ 抽出中", 20: "⏳ 解析中",
                         40: "❌ 失敗"}

                def _n(v):
                    return f"{int(v):,} 件" if v else "—"
                _rows = []
                for d in _kz_dss:
                    _nm = d.get("dataset_name", "") or ""
                    _rows.append({
                        "施設（データセット名）": _nm,
                        "状態": _mark.get(d.get("status"),
                                         kaizode.STATUS_LABELS.get(d.get("status"), d.get("status"))),
                        "KAIZODE": _n(kaizode.saved_count(d)),
                        "DB": _n(_db_counts.get(_nm)),
                        "更新": str(d.get("updated_at", ""))[5:16].replace("T", " ").replace("-", "/"),
                        "定期取得": bool(d.get("is_scheduled")),
                        "ID": d.get("dataset_id", ""),
                    })
                _df_kz = pd.DataFrame(_rows)
                st.dataframe(
                    _df_kz.drop(columns=["ID"]),
                    width="stretch", hide_index=True,
                    height=min(36 * (len(_df_kz) + 1) + 4, 560),
                    column_config={
                        "施設（データセット名）": st.column_config.TextColumn(width="medium"),
                        "状態": st.column_config.TextColumn(width="small"),
                        "KAIZODE": st.column_config.TextColumn(width="small"),
                        "DB": st.column_config.TextColumn(
                            width="small", help="— は DB にまだ無い（取り込み前・名前違い）"),
                        "更新": st.column_config.TextColumn(width="small"),
                        "定期取得": st.column_config.CheckboxColumn(width="small"),
                    },
                )
                st.caption("収集は KAIZODE 側で進みます。「✅ 解析完了」になったら取り込めます"
                           "（施設選択画面から取得したものは、終わり次第自動で取り込みます）。")
                with st.expander("データセット ID", expanded=False):
                    st.dataframe(_df_kz[["施設（データセット名）", "ID"]], hide_index=True,
                                 width="stretch")

        # ── 収集を発注 ──────────────────────────────────────────────── #
        with tab_knew:
            st.caption(
                "1行1施設。**施設名だけでもOK**（Googleマップ検索URLを自動生成して発注します）。"
                "URLまで指定したいときは「施設名,レビューURL[,取得開始日]」の形式で。"
            )
            _kz_name = st.text_input("データセット名", value="口コミ対象", key="kz_ds_name")
            _kz_lines = st.text_area(
                "施設リスト（1行1施設）", height=170, key="kz_lines",
                placeholder="容器文化ミュージアム\nトヨタ博物館\n"
                            "カップヌードルミュージアム 大阪池田,https://www.google.com/maps/...,2024-01-01",
            )
            st.caption(
                "※ 施設名だけの発注は検索ベースのため、同名施設があると取り違える可能性が"
                "あります。正確に指定したいときは Googleマップの場所URLを併記してください。"
            )
            if st.button("🛒 収集を発注する", type="primary", key="kz_create"):
                _urls = []
                for _ln in _kz_lines.splitlines():
                    _parts = [p.strip() for p in _ln.split(",")]
                    _nm = _parts[0] if _parts else ""
                    if not _nm:
                        continue
                    # URLが無ければ施設名からGoogleマップ検索URLを自動生成
                    _url = (_parts[1] if len(_parts) >= 2 and _parts[1]
                            else kaizode.maps_search_url(_nm))
                    _item = {"url": _url, "review_target_name": _nm}
                    if len(_parts) >= 3 and _parts[2]:
                        _item["since"] = _parts[2]
                    _urls.append(_item)
                if not _urls:
                    st.warning("施設名が1件も読み取れませんでした。1行に1施設名を入力してください。")
                else:
                    _n_auto = sum(1 for u in _urls if "/maps/search/" in u["url"])
                    try:
                        with st.spinner("データセットを作成中…"):
                            _ds = _kz_client.create_dataset(
                                _kz_name.strip() or "口コミ対象", _urls
                            )
                        st.success(
                            f"✅ {len(_urls)} 施設で発注しました"
                            + (f"（うち {_n_auto} 件は施設名から検索URLを自動生成）"
                               if _n_auto else "")
                            + f"（dataset_id: {_ds.get('dataset_id')}）。"
                            "収集完了後に「⬇️ DBへ取り込み」を実行してください。"
                        )
                        st.session_state.pop("kz_datasets", None)
                    except kaizode.KaizodeError as _e:
                        st.error(str(_e))

        # ── DBへ取り込み ────────────────────────────────────────────── #
        with tab_ksync:
            st.warning(
                "⚠️ **取得件数にご注意ください。** KAIZODE のプラン/モードによって、"
                "取得できるレビュー件数に上限がある場合があります。一度に数千件をDLすると、"
                "レート制限（本ツールは自動で待機）や利用上限に達することがあります。\n\n"
                "・**基本は差分取得**（前回取り込み以降のみ）\n"
                "・**「全件取り直し」は必要なときだけ**・対象を絞って実行\n"
                "・大量データはKAIZODE側の残枠を確認しつつ、日を分けるなど少量ずつが安全です"
            )
            _sc1, _sc2 = st.columns(2)
            with _sc1:
                _kz_cat = st.text_input(
                    "category（任意）", key="kz_cat", placeholder="例: 企業ミュージアム",
                )
            with _sc2:
                _html("<div style='height:28px'></div>")
                _kz_full = st.checkbox("全件取り直し（通常は差分）", key="kz_full")
            # ── 引く前に件数を調べる ─────────────────────────────── #
            #    全件引いてから「上限に当たりました」では遅い。
            #    1データセットにつき1件だけ引いて総数を読む。
            if st.button("🔍 取得できそうな件数を調べる", key="kz_plan"):
                with st.spinner("KAIZODE に件数を問い合わせ中…"):
                    st.session_state["_kz_plan"] = kaizode.plan_sync(
                        _kz_client, conn, full=_kz_full)
                st.rerun()

            _plan = st.session_state.get("_kz_plan")
            if _plan is not None:
                _pc1, _pc2, _pc3 = st.columns(3)
                _pc1.metric("取得できそう", f"{_plan.available:,} 件")
                _pc2.metric("今月の残枠", f"{_plan.remaining:,} 件")
                _pc3.metric("実際に引かれる", f"{_plan.will_fetch:,} 件")

                if _plan.exceeds:
                    st.warning(
                        f"⚠️ 残枠に **{_plan.shortfall:,} 件** 収まりません。"
                        f"実行すると {_plan.will_fetch:,} 件で打ち切られ、"
                        "残りは翌月/枠回復後になります。"
                        "対象を絞るか、上限を見直してください。"
                    )
                elif _plan.available == 0:
                    st.info("新しく取得できる口コミはありません。")
                else:
                    st.success(
                        f"✅ 残枠に収まります（実行後の残り "
                        f"{_plan.remaining - _plan.will_fetch:,} 件）。")

                if _plan.unknown:
                    st.caption(
                        f"※ {_plan.unknown} 件のデータセットは件数を返しませんでした。"
                        "見積りには 0 件として数えています（実際はもっと引かれる"
                        "可能性があります）。")

                _rows = [
                    {"データセット": d.name or d.dataset_id,
                     "状態": kaizode.STATUS_LABELS.get(d.status, d.status),
                     "取得できそう": ("—" if d.available is None
                                 else f"{d.available:,}"),
                     "差分の起点": d.since or "（全件）"}
                    for d in _plan.datasets
                ]
                if _rows:
                    st.dataframe(pd.DataFrame(_rows), width="stretch",
                                 hide_index=True)
                st.caption(
                    f"件数の確認で {_plan.probe_cost:,} 件（1データセットにつき1件）"
                    "を引いています。枠に計上済みです。")

            if st.button("⬇️ 解析完了分をDBへ取り込む", type="primary", key="kz_sync"):
                _logbox = st.container(height=260)
                try:
                    with st.spinner("同期中…（件数により数分かかります）"):
                        _res = kaizode.sync_datasets(
                            _kz_client, conn,
                            category=(_kz_cat.strip() or None),
                            full=_kz_full, log=_logbox.write,
                        )
                    st.success(
                        f"✅ 完了: 新規 {_res['inserted']:,} 件 / "
                        f"重複 {_res['skipped_dup']:,} 件 / "
                        f"取得 {_res.get('fetched', 0):,} 件 / "
                        f"{_res['datasets_synced']} データセット"
                    )
                    if _res.get("limit_reached"):
                        st.warning(
                            f"⚠️ 今月の取得上限（{_res.get('monthly_limit', kaizode.monthly_limit(conn)):,}件）"
                            "に達したため途中で停止しました。続きは翌月/枠回復後に取得されます。"
                        )
                    st.session_state.pop("_kz_plan", None)  # 見積りは古くなる
                    _topic_matrix_cached.clear()
                    data.clear_list_caches()
                except kaizode.KaizodeError as _e:
                    st.error(str(_e))
            st.caption(
                "差分取得: 前回取り込み以降のレビューだけをDLします（重複は自動スキップ）。"
            )

    # ══════════════════════════════════════════════════════════════════════ #
    # 連携設定
    # ══════════════════════════════════════════════════════════════════════ #
    elif _page == "usage":
        # 各 API の使用状況（2026-12-09）。どのサービスも「あと何回で上限か」を
        # API で教えてくれないので、アプリが数えた回数と、分かっている上限を並べる。
        from src import places as _pl  # noqa: PLC0415
        from src import places_usage as _pu  # noqa: PLC0415
        _html('<div class="vb-step">設定</div><h1 class="vb-h1">API の使用状況</h1>')
        st.caption("どのサービスも残りの回数を教えてくれる仕組みが無いため、このアプリが"
                   "数えた回数と、分かっている上限（無料枠）を並べています。正確な請求額は"
                   "各サービスの管理画面が正です。")
        from src import api_status as _as  # noqa: PLC0415
        _html(components.api_status_cards_html(_as.collect(conn)))

        def _meter(label, used, limit, unit="件", note="", nolimit="無料・無制限"):
            pct = min(used / limit, 1.0) if limit else 0.0
            tone = "#1F8A4C" if pct < .7 else ("#C27C0E" if pct < .9 else "#D1344B")
            left = f"残り {max(limit - used, 0):,} {unit}" if limit else nolimit
            _html(f'<div style="padding:10px 0;border-bottom:1px solid #EEEDE7">'
                  f'<div style="display:flex;justify-content:space-between;font-size:14px">'
                  f'<b>{escape(label)}</b><span><b>{used:,}</b>'
                  + (f' / {limit:,} {unit}' if limit else f' {unit}')
                  + f'　<span style="color:{tone};font-weight:700">{left}</span></span></div>'
                  + (f'<div style="height:8px;background:#F1F0EA;border-radius:99px;margin-top:6px;'
                     f'overflow:hidden"><div style="height:100%;width:{pct * 100:.0f}%;'
                     f'background:{tone}"></div></div>' if limit else "")
                  + (f'<div style="font-size:12px;color:#8A9098;margin-top:4px">{escape(note)}</div>'
                     if note else "") + '</div>')

        # KAIZODE
        st.subheader("KAIZODE（口コミの取得）")
        try:
            _kused = kaizode.get_monthly_usage(conn)
            _klim = kaizode.monthly_limit(conn)
            _meter(f"今月の取得件数（{kaizode.current_month()}）", _kused, _klim,
                   note="取り込んだ口コミの件数と、件数の問い合わせ（1回1件）の合計。"
                        "上限は「施設と口コミ → KAIZODE から取得」で変えられます。")
        except Exception as _e:
            st.warning(f"KAIZODE の使用状況を読めませんでした：{_e}")

        # KAIZODE の画面（右上の「レビュー残量」）の数字に合わせる。
        #   アプリ側の帳簿は取り込んだ件数を数えているだけなので、KAIZODE の管理画面で
        #   直接取得した分や、契約枠の変更とはズレる（2026-12-09）。
        with st.expander("KAIZODE の画面の数字に合わせる", expanded=False):
            st.caption("KAIZODE の管理画面右上「レビュー残量」を開いたときの "
                       "「レビュー 使用済み / 上限」をそのまま入れてください。")
            _u1, _u2 = st.columns(2)
            _new_used = _u1.number_input("使用済み（件）", min_value=0, step=1000,
                                         value=int(kaizode.get_monthly_usage(conn)),
                                         key="kz_sync_used")
            _new_lim = _u2.number_input("上限（件）", min_value=0, step=10000,
                                        max_value=kaizode.MONTHLY_LIMIT_MAX,
                                        value=int(kaizode.monthly_limit(conn)),
                                        key="kz_sync_lim")
            if st.button("この数字に合わせる", key="kz_sync_btn", type="primary"):
                kaizode.set_monthly_limit(conn, int(_new_lim))
                kaizode.set_monthly_usage(conn, int(_new_used))
                st.success(f"使用済み {int(_new_used):,} / 上限 {int(_new_lim):,} 件にしました"
                           f"（残り {max(int(_new_lim) - int(_new_used), 0):,} 件）。")
                st.rerun()

        # Google Places
        st.subheader("Google Places（施設の検索・写真）")
        _pus = _pu.usage(conn)
        # 無料枠と単価は api_status.PLACES_SPEC に集めた（2025年3月からの SKU ごと）
        for _k, (_cap, _per_k, _desc) in _as.PLACES_SPEC.items():
            _n = int(_pus.get(_k, 0))
            _over = max(_n - (_cap or 0), 0) if _cap else 0
            _note = (_desc + (f"。月{_cap:,}回まで無料、以降1,000回あたり約${_per_k:.0f}" if _cap else "")
                     + (f"。無料枠を超えた分 約{_over / 1000 * _per_k * _as.JPY_PER_USD:,.0f}円"
                        if _over else ""))
            _meter(_pl.KIND_LABELS.get(_k, _k), _n, _cap or 0, "回", _note)
        st.caption("Google Cloud コンソール → お支払い で実際の請求額を確認できます。")

        # Gemini
        st.subheader("Gemini（和訳・文章の生成）")
        import datetime as _dt  # noqa: PLC0415
        _day = (_dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(hours=8)).strftime("%Y-%m-%d")
        _plan, _rpd = _as.read_settings(conn)
        _gn = "上限は未設定（下で入れられます）"
        _meter("今日の呼び出し（日本時間17時ごろリセット）", int(_pus.get(f"gemini@{_day}", 0)),
               _rpd, "回", nolimit=_gn)
        _n429 = int(_pus.get(f"gemini_429@{_day}", 0))
        _meter("今日 上限に当たった回数（429）", _n429, 0, "回",
               "これが増えていたら上限に当たっています。待つか、有料枠にすると解消します。",
               nolimit=("上限に当たっています" if _n429 else "当たっていません"))
        _tin, _tout = int(_pus.get("gemini_tok_in", 0)), int(_pus.get("gemini_tok_out", 0))
        _usd = _tin / 1e6 * _as.GEMINI_IN_PER_M + _tout / 1e6 * _as.GEMINI_OUT_PER_M
        _meter(f"今月の呼び出し（{_pu.current_month()}）", int(_pus.get("gemini", 0)), 0, "回",
               f"トークン 入力 {_tin:,}・出力 {_tout:,}（2026-12-11 から記録）。"
               f"有料枠の単価なら約{_usd * _as.JPY_PER_USD:,.0f}円"
               f"（入力 ${_as.GEMINI_IN_PER_M}・出力 ${_as.GEMINI_OUT_PER_M} / 100万トークン）",
               nolimit=("無料枠なので請求なし" if _plan != "paid" else
                        f"約{_usd * _as.JPY_PER_USD:,.0f}円"))
        with st.expander("Gemini の契約と1日の上限を設定する", expanded=not _rpd):
            st.caption("Google AI Studio の「レート制限」（Rate limit）ページで、使っているモデルの "
                       "RPD（1日あたりのリクエスト数）を確認して入れてください。上限は契約・モデル・"
                       "時期で変わり、API からは取れません。")
            _g1, _g2 = st.columns(2)
            _new_plan = _g1.radio("契約", ["free", "paid"], index=0 if _plan != "paid" else 1,
                                  format_func=lambda v: "無料枠" if v == "free" else "有料（課金あり）",
                                  horizontal=True, key="gm_plan")
            _new_rpd = _g2.number_input("1日の上限（回）。0 は未設定", min_value=0, step=50,
                                        value=int(_rpd), key="gm_rpd")
            if st.button("保存", key="gm_save", type="primary"):
                db.set_setting(conn, _as.SET_GEMINI_PLAN, _new_plan)
                db.set_setting(conn, _as.SET_GEMINI_RPD, int(_new_rpd))
                st.rerun()
        st.caption(f"使っているモデル：{llm.current_model()}。1日・1分あたりの上限は契約（無料枠／"
                   "有料枠）とモデルで変わり、API では取れません。Google AI Studio の"
                   "「使用量」「レート制限」で確認できます。")

    elif _page == "integration":
        _html('<div class="vb-step">ツール</div>'
            '<h1 class="vb-h1">連携設定</h1>')

        # DB connection status
        _turso_url = os.environ.get("TURSO_URL")
        if not _turso_url:
            try:
                _turso_url = st.secrets.get("TURSO_URL", None)
            except Exception:
                _turso_url = None

        if _turso_url:
            _html(f"""
            <div style="display:flex;align-items:center;gap:12px;padding:16px 18px;
                        background:#fff;border:1px solid #E9E8E2;border-radius:12px;
                        margin-bottom:16px;">
              <div style="width:10px;height:10px;border-radius:50%;background:#4F8A6B;"></div>
              <div>
                <div style="font-weight:700;color:#16202B;">Turso (libSQL) — 接続済み</div>
                <div style="font-size:12px;color:#8A9098;margin-top:2px;">{_turso_url}</div>
              </div>
            </div>
            """)
        else:
            _html(f"""
            <div style="display:flex;align-items:center;gap:12px;padding:16px 18px;
                        background:#fff;border:1px solid #E9E8E2;border-radius:12px;
                        margin-bottom:16px;">
              <div style="width:10px;height:10px;border-radius:50%;background:#C9A24B;"></div>
              <div>
                <div style="font-weight:700;color:#16202B;">SQLite（ローカル）</div>
                <div style="font-size:12px;color:#8A9098;margin-top:2px;">
                  Turso 未設定 — ローカルの data/reviews.db を使用中
                </div>
              </div>
            </div>
            """)

        tab_schema, tab_guide = st.tabs(["📋 テーブルスキーマ", "📖 接続ガイド"])

        with tab_schema:
            st.code("""-- 施設マスタ
CREATE TABLE facility (
  id              INTEGER PRIMARY KEY AUTOINCREMENT,
  name            TEXT NOT NULL UNIQUE,
  type            TEXT,                    -- 'target' | 'comparison'
  category        TEXT,
  general_rating  REAL,
  total_reviews   INTEGER
);

-- 口コミ本文
CREATE TABLE review (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  facility_id INTEGER REFERENCES facility(id),
  review_id   TEXT,
  review_date TEXT,
  rating      REAL,
  text        TEXT,
  source      TEXT,
  author      TEXT
);

-- Google観点別スコア（Rooms/Service/...）
CREATE TABLE review_subscore (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  review_db_id INTEGER REFERENCES review(id),
  axis        TEXT,
  value       REAL
);

-- 定量化指標（Excel取り込み / 自動算出）
CREATE TABLE score (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  facility_id  INTEGER REFERENCES facility(id),
  metric_name  TEXT,
  value        REAL,
  scale        REAL DEFAULT 5.0
);""", language="sql")

        with tab_guide:
            st.markdown("""
### Turso への接続設定

1. [turso.tech](https://turso.tech) でアカウントを作成
2. データベースを作成し、DB URL と Auth Token を取得
3. 以下のいずれかで設定:

**Streamlit Cloud の場合** (`.streamlit/secrets.toml`):
```toml
TURSO_URL = "libsql://your-db-xxx.turso.io"
TURSO_TOKEN = "eyJh..."
```

**ローカルの場合** (環境変数):
```bash
export TURSO_URL="libsql://your-db-xxx.turso.io"
export TURSO_TOKEN="eyJh..."
```

**Gemini API キー** (LLMインサイト機能):
```toml
GEMINI_API_KEY = "AIza..."
```

**Google Maps API キー** (施設写真の自動取得):
```toml
GOOGLE_MAPS_API_KEY = "AIza..."
```
""")

            st.info(
                "Turso 未設定の場合はローカルの `data/reviews.db` を使用します。"
                "データはサーバー再起動で消えるためクラウドDBの設定を推奨します。"
            )

        st.divider()
        # ── KAIZODE の取得枠 ────────────────────────────────────── #
        #    帳簿はアプリ側で持っている（API 側ではない）。ズレたまま
        #    残枠 0 で止まり続けることがあるので、ここで直せるようにする。
        st.markdown("#### 📡 KAIZODE の取得枠（今月）")
        _q_used = kaizode.get_monthly_usage(conn)
        _q_lim = kaizode.monthly_limit(conn)
        _q_rem = max(0, _q_lim - _q_used)
        st.progress(min(1.0, _q_used / _q_lim) if _q_lim else 1.0,
                    text=f"{_q_used:,} / {_q_lim:,} 件（残り {_q_rem:,}）")
        st.caption(f"対象月: {kaizode.current_month()}（UTC基準・毎月1日に入れ替わる）")

        # 残枠 0 のとき、原因は2つしかない。どちらかを名指しする。
        if _q_lim == 0:
            st.error("⛔ **上限が 0 件**なので新規取得は行われません。下で上げてください。")
        elif _q_rem == 0:
            st.error(
                f"⚠️ **今月ぶんを使い切っています**（上限 {_q_lim:,} 件に対して "
                f"{_q_used:,} 件）。取り込み済みの口コミ件数がそのまま計上されるため、"
                "過去の一括取り込みで一度に超えることがあります。"
                "枠を上げるか、下の「今月分を開放」で帳簿を 0 に戻してください。"
            )

        _ql1, _ql2 = st.columns([2, 1])
        with _ql1:
            _q_new = st.number_input(
                "1か月に新規取得してよい口コミの件数",
                min_value=kaizode.MONTHLY_LIMIT_MIN,
                max_value=kaizode.MONTHLY_LIMIT_MAX,
                value=_q_lim, step=1000, key="q_limit_input",
                help="0 にすると新規取得を止められます。",
            )
        with _ql2:
            _html("<div style='height:28px'></div>")
            if st.button("上限を保存", type="primary", width="stretch",
                         key="q_limit_save"):
                _sv = kaizode.set_monthly_limit(conn, int(_q_new))
                st.success(f"上限を {_sv:,} 件／月にしました。")
                st.rerun()

        _qr1, _qr2 = st.columns([2, 1])
        with _qr1:
            st.caption(
                "**今月分を開放** … 今月の取得件数の帳簿を 0 に戻します。"
                "KAIZODE 側の契約枠が減るわけではありません（数えているのは"
                "このアプリだけです）。実際の契約枠を超えないか確認してから"
                "実行してください。"
            )
        with _qr2:
            _html("<div style='height:8px'></div>")
            if st.session_state.get("q_reset_confirm"):
                if st.button(f"🔓 {_q_used:,} 件を 0 に戻す", type="primary",
                             width="stretch", key="q_reset_do"):
                    kaizode.reset_monthly_usage(conn)
                    st.session_state.pop("q_reset_confirm", None)
                    st.success(f"今月分を開放しました（残枠 {_q_lim:,} 件）。")
                    st.rerun()
                if st.button("やめる", width="stretch", key="q_reset_no"):
                    st.session_state.pop("q_reset_confirm", None)
                    st.rerun()
            elif st.button("今月分を開放", width="stretch", key="q_reset"):
                st.session_state["q_reset_confirm"] = True
                st.rerun()

        st.divider()
        # ── Gemini（LLMインサイト・ページ要約）────────────────────── #
        #    KAIZODE と同じ形。恒久設定は secrets/環境変数を推奨し、
        #    無ければ**セッション限り**の入力を受ける（DB・ファイルには残さない）。
        st.markdown("#### 🤖 Gemini（LLMインサイト・ページ要約）")
        _g_key = llm.get_api_key()
        _g_src = llm.api_key_source()
        if _g_key:
            _gc1, _gc2, _gc3 = st.columns([3, 1, 1])
            with _gc1:
                st.caption(
                    f"🔑 APIキー: 設定済み（{_g_src}・末尾 …{_g_key[-4:]}）"
                    f"／ モデル {llm.current_model()}"
                )
            with _gc2:
                if st.button("接続を確認", key="gm_ping", width="stretch"):
                    _ok, _msg = llm.ping(_g_key)
                    (st.success if _ok else st.error)(_msg)
            with _gc3:
                if _g_src == "セッション入力":
                    if st.button("🔒 破棄", key="gm_clear", width="stretch"):
                        st.session_state.pop(llm.SESSION_KEY, None)
                        st.rerun()
        else:
            st.info(
                "Gemini の APIキーが未設定です。恒久利用は secrets の "
                "`GEMINI_API_KEY` を推奨。下で入力した場合は"
                "**このセッション限り**で使用し、DBやファイルには保存しません。"
                "キーは https://aistudio.google.com/ で取得できます。"
            )
            _g_in = st.text_input("Gemini APIキー（セッション限り）",
                                  type="password", key="gm_key_input")
            _gb1, _gb2 = st.columns([1, 3])
            with _gb1:
                if st.button("このセッションで使用する", type="primary",
                             key="gm_key_use", width="stretch"):
                    if _g_in.strip():
                        st.session_state[llm.SESSION_KEY] = _g_in.strip()
                        st.rerun()
                    else:
                        st.warning("APIキーを入力してください。")
        st.caption(
            "使いどころ: 変化点の説明・代表口コミの選定・ディスカッション"
            "ポイント・各ページの要点。いずれも管理モードでの生成時だけ"
            "呼び出し、レポートの閲覧では課金されません。"
        )
        st.divider()

        st.markdown("#### 🖼 施設写真の自動取得（Google Places）")
        #    Gemini と同じ形。恒久設定は secrets/環境変数を推奨し、
        #    無ければ**セッション限り**の入力を受ける（DB・ファイルには残さない）。
        _gm = places.get_api_key()
        _gm_src = places.api_key_source()
        if _gm:
            _mc1, _mc2, _mc3 = st.columns([3, 1, 1])
            with _mc1:
                st.caption(
                    f"🔑 APIキー: 設定済み（{_gm_src}・末尾 …{_gm[-4:]}）"
                )
            with _mc2:
                if st.button("接続を確認", key="pl_ping", width="stretch"):
                    _ok, _msg = places.ping(_gm)
                    (st.success if _ok else st.error)(_msg)
            with _mc3:
                if _gm_src == "セッション入力":
                    if st.button("🔒 破棄", key="pl_clear", width="stretch"):
                        st.session_state.pop(places.SESSION_KEY, None)
                        st.rerun()
        else:
            st.info(
                "GOOGLE_MAPS_API_KEY が未設定です。設定すると、写真が登録されて"
                "いない施設の枠を Google の写真で埋めます。恒久利用は secrets の "
                "`GOOGLE_MAPS_API_KEY` を推奨。下で入力した場合は"
                "**このセッション限り**で使用し、DBやファイルには保存しません。"
                "キーは https://console.cloud.google.com/ で取得し、"
                "**Places API (New)** を有効にしてください。"
            )
            _gm_in = st.text_input("Google Maps APIキー（セッション限り）",
                                   type="password", key="pl_key_input")
            _mb1, _mb2 = st.columns([1, 3])
            with _mb1:
                if st.button("このセッションで使用する", type="primary",
                             key="pl_key_use", width="stretch"):
                    if _gm_in.strip():
                        st.session_state[places.SESSION_KEY] = _gm_in.strip()
                        st.rerun()
                    else:
                        st.warning("APIキーを入力してください。")
        # ── 呼び出し回数の帳簿 ──────────────────────────────── #
        #    Google 側に「今月いくら使ったか」を安く聞く口が無いので、
        #    呼んだ本人が数える。金額は断定しない（SKU階層は料金表が正）。
        _pu = places_usage.usage(conn)
        _pu_total = sum(_pu.values())
        st.markdown(f"**今月の呼び出し: {_pu_total:,} 回**"
                    f"（{places_usage.current_month()}・UTC基準）")
        if _pu:
            st.dataframe(
                pd.DataFrame([
                    {"呼び出しの種類": places.KIND_LABELS.get(_k, _k),
                     "回数": _v}
                    for _k, _v in sorted(_pu.items(), key=lambda kv: -kv[1])
                ]),
                width="stretch", hide_index=True,
            )
            _past = [_m for _m in places_usage.months(conn, 7)
                     if _m != places_usage.current_month()]
            if _past:
                st.caption("過去の月: " + "　".join(
                    f"{_m} {places_usage.total(conn, _m):,}回" for _m in _past))
        else:
            st.caption("まだ呼び出しの記録がありません。")
        st.info(
            "数えているのは**回数と、その形**だけです。金額はここでは出しません。"
            "Places は 2025年3月から SKU 階層（Essentials / Pro / Enterprise）"
            "ごとに単価と無料枠が分かれていて、どの階層になるかは要求した"
            "フィールドで決まります。**実際の階層と金額は "
            "Google Cloud の請求画面が正**なので、この回数と突き合わせて"
            "確認してください。予算アラートの設定も勧めます。"
        )

        st.checkbox(
            "分析プレビューで施設写真を自動取得する",
            value=st.session_state.get("use_places_photos", True),
            key="use_places_photos", disabled=not _gm,
        )
        _pid_n = conn.execute(
            "SELECT COUNT(*) FROM facility WHERE place_id IS NOT NULL"
        ).fetchone()[0]
        _fac_n = conn.execute("SELECT COUNT(*) FROM facility").fetchone()[0]
        st.caption(f"place_id を記録済み: {_pid_n} / {_fac_n} 施設")

        st.warning(
            "**規約上の制約**\n\n"
            "Google Maps Platform では、Places のコンテンツのうち無期限に保存して"
            "よいのは **place_id だけ**です（写真・名称・評価は都度取得）。\n\n"
            "そのため取得した写真は **画面プレビューにしか出ません**。"
            "PowerPoint に焼き込むのは保存・再配布にあたるため、"
            "配布資料の写真枠は手動アップロードしたぶんだけが入ります。\n\n"
            "課金はレポートを開いた回数で決まります（1回あたり最大12呼び出し）。"
            "Google Cloud 側で予算アラートを設定しておくことを勧めます。"
        )

    elif _page == "account":
        _html('<div class="vb-step">ツール</div>'
            '<h1 class="vb-h1">アカウント</h1>')

        _me = st.session_state.get("admin_email") or "—"
        _gate_signup = bool(auth.signup_code())
        _gate_master = bool(auth.admin_password())
        _html(f"""
        <div style="display:flex;align-items:center;gap:12px;padding:16px 18px;
                    background:#fff;border:1px solid #E9E8E2;border-radius:12px;
                    margin-bottom:16px;">
          <div style="width:10px;height:10px;border-radius:50%;background:#4F8A6B;"></div>
          <div>
            <div style="font-weight:700;color:#16202B;">ログイン中: {escape(str(_me))}</div>
            <div style="font-size:12px;color:#8A9098;margin-top:2px;">
              招待コード(SIGNUP_CODE): {"設定済み ✅" if _gate_signup else "未設定 —（新規登録は無効）"}
              ／ 非常口(ADMIN_PASSWORD): {"設定済み ✅" if _gate_master else "未設定 —"}
            </div>
          </div>
        </div>
        """)

        tab_users, tab_add, tab_pw = st.tabs(
            ["👥 ユーザー一覧", "➕ ユーザー追加", "🔑 自分のパスワード変更"]
        )

        # ── ユーザー一覧 ─────────────────────────────────────────────── #
        with tab_users:
            try:
                _users = auth.list_users(conn)
            except Exception as _e:
                _users = []
                st.error(f"ユーザー一覧を取得できませんでした: {_e}")
            if not _users:
                st.caption("登録済みアカウントはまだありません。"
                           "（非常口パスワードでログイン中の可能性があります）")
            else:
                st.caption(f"{len(_users)} 件のアカウント")
                for _u in _users:
                    _uc1, _uc2, _uc3 = st.columns([3, 2, 1])
                    with _uc1:
                        _html(f"<div style='padding:8px 0;font-weight:600;color:#16202B;'>"
                            f"{escape(_u['email'])}</div>")
                    with _uc2:
                        _html(f"<div style='padding:8px 0;font-size:12px;color:#8A9098;'>"
                            f"{escape(str(_u.get('created_at') or ''))[:10]}</div>")
                    with _uc3:
                        _is_self = (auth.normalize_email(str(_me)) == _u["email"])
                        if st.button("削除", key=f"deluser_{_u['email']}",
                                     width="stretch", disabled=_is_self,
                                     help="ログイン中の自分は削除できません" if _is_self else None):
                            auth.delete_user(conn, _u["email"])
                            st.toast(f"{_u['email']} を削除しました。", icon="🗑️")
                            st.rerun()

        # ── ユーザー追加（ログイン済み管理者が招待コード無しで追加）──── #
        with tab_add:
            st.caption("ログイン中の管理者は、招待コードなしで新しいアカウントを追加できます。")
            with st.form("account_add_user"):
                _nem = st.text_input("メールアドレス", key="acc_add_email")
                _npw = st.text_input("パスワード（8文字以上）", type="password",
                                     key="acc_add_pw")
                _add = st.form_submit_button("➕ 追加", type="primary")
            if _add:
                try:
                    auth.create_user(conn, _nem, _npw)
                    st.success(f"{auth.normalize_email(_nem)} を追加しました。")
                    st.rerun()
                except auth.AuthError as _e:
                    st.error(str(_e))
                except Exception as _e:
                    st.error(f"追加に失敗しました: {_e}")

        # ── 自分のパスワード変更 ─────────────────────────────────────── #
        with tab_pw:
            _me_norm = auth.normalize_email(str(_me))
            _is_account = bool(_me_norm) and auth.user_exists(conn, _me_norm)
            if not _is_account:
                st.info("非常口パスワードでログイン中のため、ここでは変更できません。"
                        "アカウントを作成するとパスワードを管理できます。")
            else:
                with st.form("account_change_pw"):
                    _cur = st.text_input("現在のパスワード", type="password", key="acc_cur_pw")
                    _new1 = st.text_input("新しいパスワード（8文字以上）", type="password",
                                          key="acc_new_pw1")
                    _new2 = st.text_input("新しいパスワード（確認）", type="password",
                                          key="acc_new_pw2")
                    _chg = st.form_submit_button("🔑 変更", type="primary")
                if _chg:
                    if not auth.authenticate(conn, _me_norm, _cur):
                        time.sleep(1)
                        st.error("現在のパスワードが違います。")
                    elif _new1 != _new2:
                        st.error("新しいパスワード（確認）が一致しません。")
                    else:
                        try:
                            auth.set_password(conn, _me_norm, _new1)
                            st.success("パスワードを変更しました。")
                        except auth.AuthError as _e:
                            st.error(str(_e))
