"""Presentational helpers (HTML builders + small widgets) for the VoiceBAUM UI."""
from __future__ import annotations

import time

import re
from html import escape

import streamlit as st

from src import db
from src.ui import data
from src.ui.theme import ACCENT, ACCENT_SOFT


def facility_card(name: str) -> None:
    """Render a facility info card with key stats."""
    stats = data.facility_stats(name)        # キャッシュ（書き込みで消える）
    if not stats:
        return
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("口コミ数", f"{stats['n_reviews']} 件")
    c2.metric("本文あり", f"{stats['n_text_reviews']} 件")
    c3.metric(
        "平均評点",
        f"★{stats['avg_rating']}" if stats["avg_rating"] else "-",
    )
    c4.metric(
        "スコア軸",
        f"{len(stats['score_axes'])} 軸" if stats["score_axes"] else "なし",
    )
    if stats["date_oldest"] != "-":
        st.caption(f"口コミ期間: {stats['date_oldest']} 〜 {stats['date_newest']}")


# 分析の工程（2026-12-07 に実際の処理の順に合わせて作り直した）。
#   以前の6つは旧画面時代の並びのままで、「収集中」と出るのに取得はせず、
#   和訳は工程に無く、時間の大半を占める生成AIが最後の1ステップ（83%）に
#   まとめて入っていた。止まって見える一因。
LOADING_STEPS = [
    ("口コミを読み込み",          "DBから対象施設と比較施設の口コミを読み込んでいます"),
    ("言語判定・和訳",            "日本語以外の口コミを見つけて和訳しています"),
    ("スコアを計算",              "観点ごとの感情スコアと特徴キーワードを計算しています"),
    ("文章を作成（生成AI）",      "強み・弱み、ページごとの要点などを生成AIに書かせています"),
    ("レポートを組み立て",        "スライドとPowerPointを仕上げています"),
]

_STEP_SUBTITLES = [s[0] for s in LOADING_STEPS]
_STEP_HINTS     = [s[1] for s in LOADING_STEPS]


def _detail_with_animated_numbers(text: str) -> str:
    """数字部分を slide-in アニメーション付き span でラップ（XSS安全）。

    例: "90 施設・457 件" →
        <span class="vb-num">90</span> 施設・<span class="vb-num">457</span> 件
    """
    escaped = escape(text)
    return re.sub(
        r"(\d[\d,]*)",
        r'<span class="vb-num">\1</span>',
        escaped,
    )


_ANIM_CSS = """
<style>
/* ── パルスドット ── */
@keyframes vb-pulse {
  0%,100% { opacity:.3; transform:scale(.65); }
  50%      { opacity:1;  transform:scale(1);   }
}
/* ── 数字スライドイン ── */
@keyframes vb-numslide {
  from { transform:translateY(-5px) scale(.9); opacity:0; }
  to   { transform:translateY(0)    scale(1);  opacity:1; }
}
.vb-num {
  display:inline-block; font-weight:800; font-variant-numeric:tabular-nums;
  animation:vb-numslide .22s cubic-bezier(.2,.8,.3,1) both;
}
/* ── スイープバー（Python ブロック中も動き続ける） ── */
@keyframes vb-sweep {
  0%   { left:-35%; }
  100% { left:110%; }
}
.vb-sweep {
  position:relative; height:3px; background:#EDE9E2;
  border-radius:99px; overflow:hidden; margin-top:9px;
}
.vb-sweep::after {
  content:''; position:absolute; top:0; width:35%; height:100%;
  background:linear-gradient(90deg,transparent,VAR_ACCENT,transparent);
  border-radius:99px;
  animation:vb-sweep 1.6s cubic-bezier(.4,0,.6,1) infinite;
}
/* ── 「...」ドット ── */
@keyframes vb-dot1 { 0%,24%,100%{opacity:0} 33%,90%{opacity:1} }
@keyframes vb-dot2 { 0%,44%,100%{opacity:0} 53%,90%{opacity:1} }
@keyframes vb-dot3 { 0%,64%,100%{opacity:0} 73%,90%{opacity:1} }
.vb-dot { display:inline-block; }
.vb-dot:nth-child(1) { animation:vb-dot1 1.5s infinite; }
.vb-dot:nth-child(2) { animation:vb-dot2 1.5s infinite; }
.vb-dot:nth-child(3) { animation:vb-dot3 1.5s infinite; }
/* ── 経過秒カウンター（Chromium のみ、非対応ブラウザは非表示） ── */
@supports (animation-timeline:scroll()) {}
@property --vb-sec { syntax:'<integer>'; initial-value:0; inherits:false; }
@keyframes vb-tick { to { --vb-sec:7200; } }
.vb-timer {
  --vb-sec:0;
  animation:vb-tick 7200s steps(7200,end) forwards;
  counter-reset:vbsec var(--vb-sec);
  font-size:11px; color:#A7ABB0; margin-top:6px;
}
.vb-timer::before { content:counter(vbsec) '秒経過 — 完了まで今しばらくお待ちください'; }
</style>
"""


# 施設選択画面（setup_screen）と同じピンク。旧画面の紫（ACCENT）から揃えた。
_LOAD_ACCENT = "#E8386A"
_LOAD_SOFT = "#FDE7EE"

# 再描画（1秒ごと）がこれだけ来なければ「接続が切れた」を出す（秒）
STALE_SECS = 20

# 同じ工程にこれ以上いたら「止まっているかも」を出す（秒）。
# 生成AIの1回の呼び出しは最大60秒で切れる（src/llm.py の timeout）。
STALL_SECS = 90


def loading_card_html(current: int, detail: str = "",
                      server_secs: float | None = None,
                      frac: float = 0.0, counter: str = "",
                      log: list | None = None, phase: str | None = None,
                      warnings: list | None = None,
                      stall_secs: float = STALL_SECS, watch: bool = False,
                      warn_steps: dict | None = None,
                      mem_mb: float | None = None) -> str:
    """Full-screen loading overlay — step list with per-step detail text.

    `current` = index of the step currently running (0-based).
    `detail`  = fine-grained message shown directly under the active step.
    `server_secs` = サーバ側で測ったこの工程の経過秒。
    `log`     = 終わった工程と所要秒 [(工程名, 秒), ...]。下に一覧で出す。
    `phase`   = いまの工程名（log の続きとして「実行中」で出す）。
    `warnings`= 失敗したが分析は続けた処理（和訳・生成AIなど）。黙って
                捨てると「文章が空なのに理由が分からない」になるので見せる。
    `stall_secs` を超えて同じ工程にいるときは、止まっている可能性を明示する。

    CSS animations (sweep bar / dots / timer) continue client-side even while
    Python is blocked by synchronous computation.

    ただし CSS の経過秒はブラウザ側だけで進むので、**サーバが死んでいても
    数字は増え続ける**（止まっているのに動いて見える）。server_secs を渡すと
    サーバ側で測った値を併記するので、そこが止まっていれば本当に止まっている。
    """
    total = len(LOADING_STEPS)
    done = min(current, total)
    # バーは工程の中の進み具合（frac）も足す。工程の数だけで出すと、
    # 生成AIを十数回呼ぶ間ずっと同じ%で止まって見える。
    frac = max(0.0, min(float(frac or 0), 0.99)) if current < total else 0.0
    pct = round(100 * (done + frac) / total)
    all_done = current >= total

    subtitle = "完了しました ✓" if all_done else _STEP_SUBTITLES[min(current, total - 1)]
    anim_css = _ANIM_CSS.replace("VAR_ACCENT", _LOAD_ACCENT)

    rows = []
    for i, (label, hint) in enumerate(LOADING_STEPS):
        if i < current:
            icon = (
                f'<div style="flex:none;width:22px;height:22px;border-radius:50%;'
                f'background:{_LOAD_ACCENT};display:flex;align-items:center;justify-content:center;'
                'color:#fff;font-size:12px;font-weight:800;">✓</div>'
            )
            row_body = (
                f'<div style="font-size:13.5px;font-weight:700;color:#3A434E;">{escape(label)}</div>'
            )
        elif i == current:
            icon = (
                f'<div style="flex:none;width:22px;height:22px;border-radius:50%;'
                f'border:2.5px solid {_LOAD_ACCENT};background:{_LOAD_SOFT};'
                'display:flex;align-items:center;justify-content:center;">'
                f'<div style="width:9px;height:9px;border-radius:50%;background:{_LOAD_ACCENT};'
                'animation:vb-pulse 1.1s ease-in-out infinite;"></div></div>'
            )
            active_detail = detail or hint
            dots = ('<span class="vb-dot">.</span>' * 3)
            row_body = (
                # ステップ名 + 動くドット
                f'<div style="font-size:13.5px;font-weight:800;color:#16202B;">'
                f'{escape(label)}<span style="letter-spacing:1px;color:{_LOAD_ACCENT};">{dots}</span>'
                + (f'<span style="margin-left:8px;font-size:12px;color:{_LOAD_ACCENT};">{escape(counter)}</span>'
                   if counter else "") + '</div>'
                # 詳細テキスト（数字アニメ付き）
                # 詳細は2行ぶん確保（1行⇄2行で下の行が上下しないように）
                f'<div style="font-size:11.5px;color:{_LOAD_ACCENT};margin-top:3px;line-height:1.55;'
                'min-height:3.1em;">'
                f'▷ {_detail_with_animated_numbers(active_detail)}</div>'
                # スイープバー
                '<div class="vb-sweep"></div>'
                # 経過秒カウンター（CSS＝ブラウザ側 / server_secs＝サーバ側）
                + ('<div class="vb-timer"></div>' if server_secs is None else
                   '<div style="font-size:11px;color:#A7ABB0;margin-top:6px;">'
                   f'この工程 {server_secs:,.0f} 秒経過'
                   '（サーバ側の計測。増えなくなったら止まっています）'
                   + (f'・メモリ {mem_mb:,.0f}MB' if mem_mb else '') + '</div>')
            )
        else:
            icon = (
                '<div style="flex:none;width:22px;height:22px;border-radius:50%;'
                'border:2px solid #D8D4CE;background:#F4F3EF;"></div>'
            )
            row_body = (
                f'<div style="font-size:13.5px;color:#B0B4BC;">{escape(label)}</div>'
            )

        n_w = int((warn_steps or {}).get(i, 0))
        badge = (f'<span style="flex:none;font-size:11px;font-weight:700;color:#8A1F1F;'
                 f'background:#FDEEEE;border:1px solid #E7A3A3;border-radius:999px;'
                 f'padding:1px 8px;margin-top:2px;">⚠ {n_w}件</span>' if n_w else "")
        rows.append(
            '<div style="display:flex;align-items:flex-start;gap:12px;padding:7px 0;">'
            f'{icon}<div style="flex:1;min-width:0;">{row_body}</div>{badge}</div>'
        )

    progress = (
        '<div style="margin:4px 0 16px;">'
        '<div style="display:flex;justify-content:space-between;align-items:baseline;'
        'font-size:12.5px;font-weight:700;color:#5B6672;margin-bottom:8px;">'
        f'<span>{done} / {total} ステップ完了</span>'
        f'<span style="font-size:18px;font-weight:800;color:{_LOAD_ACCENT};">{pct}%</span></div>'
        '<div style="height:9px;background:#F1F0EA;border-radius:99px;overflow:hidden;">'
        f'<div style="height:100%;width:{pct}%;background:{_LOAD_ACCENT};border-radius:99px;'
        'transition:width .4s ease;"></div></div></div>'
    )
    # 工程ごとの記録（終わったもの＋いまのもの）。ステップ6つだけだと
    # 1ステップの中で数分黙ることがあり、止まって見えた（2026-12-07）。
    log_rows = []
    for name, secs in (log or [])[-4:]:
        log_rows.append(
            '<div style="display:flex;justify-content:space-between;gap:12px;">'
            f'<span>✓ {escape(str(name))}</span><span>{float(secs):,.1f} 秒</span></div>')
    if phase:
        cur = f"{server_secs:,.0f} 秒" if server_secs is not None else ""
        log_rows.append(
            '<div style="display:flex;justify-content:space-between;gap:12px;'
            f'color:{_LOAD_ACCENT};font-weight:700;">'
            f'<span>▶ {escape(str(phase))}</span><span>{cur}</span></div>')
    log_html = ""
    if log_rows:
        log_html = ('<div style="margin-top:12px;padding-top:10px;border-top:1px solid #EEEDE7;'
                    'font-size:11.5px;color:#5B6672;line-height:1.8;">'
                    f'<div style="font-weight:800;color:#3A434E;margin-bottom:2px;">処理の記録'
                    f'（{len(log or [])} 工程完了）</div>'
                    + "".join(log_rows) + '</div>')
    stall_html = ""
    if server_secs is not None and server_secs >= stall_secs:
        stall_html = (
            '<div style="margin-top:10px;padding:10px 12px;border-radius:10px;'
            'background:#FFF6E5;border:1px solid #F0C36D;font-size:12px;color:#7A5300;'
            'line-height:1.6;">'
            f'「{escape(str(phase or "この工程"))}」で {server_secs:,.0f} 秒止まっています。'
            '生成AIの応答待ち（1回最大60秒）なら、もう少しで進みます。'
            '3分以上変わらなければ、下の「分析を中止する」で戻ってやり直してください。</div>')
    warn_html = ""
    if warnings:
        warn_html = (
            '<div style="margin-top:10px;padding:10px 12px;border-radius:10px;'
            'background:#FDEEEE;border:1px solid #E7A3A3;font-size:12px;color:#8A1F1F;'
            'line-height:1.6;"><b>うまくいかなかった処理（分析は続けています）</b>'
            + f"（{len(warnings)} 件）"
            # 全文を折り返して出す（切ると肝心の理由が「mo…」で消える）
            # 全件出す（多いときは枠の中でスクロール）
            + "<div style='max-height:160px;overflow-y:auto;margin-top:4px'>"
            + "".join(f"<div style='word-break:break-all'>・{escape(str(w))}</div>"
                      for w in warnings) + '</div></div>')
    # サーバが落ちた・接続が切れたときの見張り（ブラウザ側だけで動く）。
    #   1秒ごとの再描画のたびに animation-name を a/b と入れ替えるので、
    #   アニメーションは毎回最初からやり直しになり、表示されない。再描画が
    #   STALE_SECS 来なくなったときだけ最後まで進んで見える。
    #   分析中は Streamlit の「接続中」表示を隠しているので、これが無いと
    #   サーバが落ちても数字が止まるだけで何も出なかった（2026-12-07）。
    flip = "a" if int(time.time()) % 2 == 0 else "b"
    stale_html = "" if not watch else (
        f'<div class="vb-stale" style="animation:vb-stale-{flip} {STALE_SECS}s steps(1,end) forwards;'
        'margin-top:10px;padding:10px 12px;border-radius:10px;background:#FDEEEE;'
        'border:1px solid #E7A3A3;font-size:12.5px;color:#8A1F1F;line-height:1.6;">'
        f'<b>サーバからの更新が {STALE_SECS} 秒以上止まっています。</b><br>'
        'サーバが再起動したか、接続が切れた可能性があります。ページを再読み込みして、'
        'もう一度分析してください（進んだぶんの計算は残っています）。</div>'
        '<style>@keyframes vb-stale-a{0%{opacity:0;max-height:0;padding:0;border-width:0;margin:0}'
        '100%{opacity:1}}@keyframes vb-stale-b{0%{opacity:0;max-height:0;padding:0;border-width:0;margin:0}'
        '100%{opacity:1}}.vb-stale{overflow:hidden}</style>')
    return (
        '<div style="position:fixed;inset:0;z-index:2147483000;background:#F4F5F8;'
        "font-family:'Noto Sans JP',sans-serif;"
        # 縦中央だと中身の行数が変わるたびにカードが上下に動く（2026-12-09
        # 「ガクガクしてパネルが動く」）。上寄せ・高さ固定にする。
        'display:flex;align-items:flex-start;justify-content:center;'
        'padding:min(9vh,72px) 20px 20px;">'
        f'{anim_css}'
        "<style>@import url('https://fonts.googleapis.com/css2?family=Noto+Sans+JP:"
        "wght@400;500;700;800&display=swap');"
        ".vb-load-card,.vb-load-card *{font-family:'Noto Sans JP',sans-serif!important}</style>"
        # 中止ボタン（画面下に固定）と重ならないよう、カードは下を空けて中でスクロール
        '<div class="vb-load-card" style="margin:0;width:100%;box-sizing:border-box;'
        'height:min(640px,calc(100vh - min(9vh,72px) - 110px));overflow-y:auto;">'
        '<div class="vb-load-title">レポートを作っています…</div>'
        f'<div class="vb-load-sub">{escape(subtitle)}</div>'
        + progress
        + "".join(rows)
        + stale_html + stall_html + warn_html + log_html
        + "</div></div>"
    )


def selected_card_html(name: str, meta: dict[str, str]) -> str:
    """Selected-facility card (magenta ring + tinted icon + name + area)."""
    sub = meta.get(name, "")
    return (
        f'<div style="display:flex;align-items:center;gap:14px;padding:16px 18px;'
        f'border:2px solid {ACCENT};border-radius:16px;background:#fff;'
        'box-shadow:0 1px 2px rgba(20,30,40,.04),0 12px 30px rgba(20,30,40,.05);">'
        f'<span style="width:46px;height:46px;flex:none;border-radius:12px;background:{ACCENT_SOFT};'
        f'color:{ACCENT};display:flex;align-items:center;justify-content:center;'
        f'font-weight:800;font-size:18px;">{escape(name[:1])}</span>'
        '<span style="flex:1;min-width:0;display:flex;flex-direction:column;">'
        f'<span style="font-weight:800;font-size:17px;color:#16202B;overflow:hidden;'
        f'text-overflow:ellipsis;white-space:nowrap;">{escape(name)}</span>'
        f'<span style="font-size:13px;color:#8A9098;margin-top:2px;">{escape(sub)}</span></span></div>'
    )


def collect_card_html(rows: list, failed: list | None = None) -> str:
    """分析中の画面の「口コミを取得（KAIZODE）」の段（2026-12-09）。

    「口コミを取得して分析する」を押したら、取得の進み具合も分析と同じ画面に
    出す。rows は [(施設名, 進み%, 状態, 失敗か), ...]。下に分析の5工程を
    まだ始まっていない形で並べ、次に何が起きるかを見せる。
    """
    acc = _LOAD_ACCENT
    done = sum(p for _n, p, _l, _b in rows) / (100 * max(len(rows), 1))
    bars = "".join(
        '<div style="display:flex;align-items:center;gap:10px;padding:4px 0;">'
        f'<div style="flex:0 0 40%;font-size:12.5px;font-weight:700;color:#16202B;'
        f'white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">{escape(n)}</div>'
        '<div style="flex:1;height:7px;border-radius:99px;background:#F1F0EA;overflow:hidden;">'
        f'<div style="height:100%;width:{p}%;background:{"#C9CDD6" if bad else acc};'
        'transition:width .4s ease;"></div></div>'
        f'<div style="flex:0 0 24%;font-size:11.5px;color:{acc if bad else "#8A9098"};">'
        f'{escape(lb)}</div></div>'
        for n, p, lb, bad in rows)
    if failed:
        bars += (f'<div style="font-size:12px;color:{acc};margin-top:6px;">'
                 f'取得できなかった施設：{escape("、".join(failed))}</div>')
    head = (
        '<div style="display:flex;align-items:flex-start;gap:12px;padding:7px 0;">'
        f'<div style="flex:none;width:22px;height:22px;border-radius:50%;border:2.5px solid {acc};'
        f'background:{_LOAD_SOFT};display:flex;align-items:center;justify-content:center;">'
        f'<div style="width:9px;height:9px;border-radius:50%;background:{acc};'
        'animation:vb-pulse 1.1s ease-in-out infinite;"></div></div>'
        '<div style="flex:1;min-width:0;">'
        '<div style="font-size:13.5px;font-weight:800;color:#16202B;">口コミを取得（KAIZODE）</div>'
        f'<div style="font-size:11.5px;color:{acc};margin:3px 0 6px;">'
        '▷ 施設ごとに数分かかります。終わったものから取り込み、全部そろったら分析に進みます</div>'
        f'{bars}</div></div>')
    rest = "".join(
        '<div style="display:flex;align-items:flex-start;gap:12px;padding:7px 0;">'
        '<div style="flex:none;width:22px;height:22px;border-radius:50%;'
        'border:2px solid #D8D4CE;background:#F4F3EF;"></div>'
        f'<div style="font-size:13.5px;color:#B0B4BC;">{escape(lb)}</div></div>'
        for lb, _h in LOADING_STEPS)
    pct = round(100 * done / (len(LOADING_STEPS) + 1))
    anim_css = _ANIM_CSS.replace("VAR_ACCENT", acc)
    return (
        '<div style="position:fixed;inset:0;z-index:2147483000;background:#F4F5F8;'
        "font-family:'Noto Sans JP',sans-serif;"
        # 縦中央だと中身の行数が変わるたびにカードが上下に動く（2026-12-09
        # 「ガクガクしてパネルが動く」）。上寄せ・高さ固定にする。
        'display:flex;align-items:flex-start;justify-content:center;'
        'padding:min(9vh,72px) 20px 20px;">'
        f'{anim_css}'
        '<div class="vb-load-card" style="margin:0;width:100%;box-sizing:border-box;'
        'height:min(640px,calc(100vh - min(9vh,72px) - 110px));overflow-y:auto;">'
        '<div class="vb-load-title">レポートを作っています…</div>'
        '<div class="vb-load-sub">口コミを取得しています</div>'
        '<div style="margin:4px 0 16px;"><div style="display:flex;justify-content:space-between;'
        'align-items:baseline;font-size:12.5px;font-weight:700;color:#5B6672;margin-bottom:8px;">'
        f'<span>0 / {len(LOADING_STEPS) + 1} ステップ完了</span>'
        f'<span style="font-size:18px;font-weight:800;color:{acc};">{pct}%</span></div>'
        '<div style="height:9px;background:#F1F0EA;border-radius:99px;overflow:hidden;">'
        f'<div style="height:100%;width:{pct}%;background:{acc};border-radius:99px;'
        'transition:width .4s ease;"></div></div></div>'
        + head + rest + '</div></div>')


# ── API の使用状況カード（ダッシュボード・API の使用状況ページ。2026-12-11） ──────
_API_TONE = {"ok": ("#1F8A4C", "#E7F4EC"), "warn": ("#B26A00", "#FDF1DE"),
             "over": ("#C7253E", "#FBE4E8")}


def api_status_cards_html(statuses) -> str:
    """api_status.Status の並びを、高さのそろった横並びカードにする。"""
    cards = []
    for s in statuses:
        fg, bg = _API_TONE.get(s.level, _API_TONE["ok"])
        bar = ""
        if s.pct is not None:
            w = max(min(s.pct, 1.0), 0.0) * 100
            bar = ('<div style="height:8px;background:#F1F0EA;border-radius:99px;'
                   f'overflow:hidden;margin:10px 0 4px"><div style="height:100%;width:{w:.0f}%;'
                   f'background:{fg};border-radius:99px"></div></div>')
        lines = "".join(f'<li style="margin:3px 0">{escape(x)}</li>' for x in s.lines)
        cards.append(
            '<div style="background:#fff;border:1px solid #E6E4DC;border-radius:14px;'
            'padding:16px 18px;display:flex;flex-direction:column;min-width:0">'
            '<div style="display:flex;justify-content:space-between;align-items:center;gap:8px">'
            f'<span style="font-size:14px;font-weight:700;color:#2B2F36">{escape(s.service)}</span>'
            f'<span style="font-size:12px;font-weight:700;color:{fg};background:{bg};'
            f'padding:3px 10px;border-radius:99px;white-space:nowrap">{escape(s.label)}</span></div>'
            f'<div style="font-size:24px;font-weight:800;color:#1E2228;margin-top:10px;'
            f'font-variant-numeric:tabular-nums">{escape(s.headline)}</div>'
            + bar +
            f'<ul style="list-style:none;padding:0;margin:6px 0 0;font-size:13px;color:#4A5059;'
            f'line-height:1.5">{lines}</ul>'
            + (f'<div style="margin-top:auto;padding-top:10px;font-size:11.5px;color:#8A9098">'
               f'{escape(s.note)}</div>' if s.note else "")
            + '</div>')
    return ('<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));'
            'gap:16px;align-items:stretch;margin-bottom:20px">' + "".join(cards) + '</div>')
