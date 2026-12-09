"""Global CSS / design tokens for the VoiceBAUM Streamlit UI.

Extracted verbatim from app.py so the design lives in one place and
app.py stays a thin orchestrator. inject_global_css() must be called
once, right after st.set_page_config().
"""
import streamlit as st

from .markup import html as _html

from .. import report_theme

ACCENT = "#B0338A"
ACCENT_SOFT = "rgba(176,51,138,0.09)"
ACCENT_RING = "rgba(176,51,138,0.22)"


def inject_global_css() -> None:
    # レポート側の見出しは 800。Noto Sans JP の 800 を読まないと合成太字になり、
    # 和文だけ字面が崩れるので、URL は report_theme.FONT_URL に一本化する。
    _html(f"""
    <link rel="preconnect" href="https://fonts.googleapis.com">
    <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
    <link href="{report_theme.FONT_URL}" rel="stylesheet">
    <style>
    /* 再描画中に前の画面を半透明にする Streamlit の既定をやめる。
       ボタンを押すたびに画面全体が薄くなってから切り替わり、気持ち悪いと
       指摘された（2026-12-09）。古い要素は data-stale="true" が付いて
       opacity が下がるので、常に不透明・遷移なしにする。
       右上の「Running…」表示も同じ理由で隠す。 */
    [data-stale="true"], .stale-element, [data-testid="stAppViewContainer"] [data-stale]{{
      opacity: 1 !important; transition: none !important; filter: none !important;
    }}
    [data-testid="stStatusWidget"]{{ visibility: hidden !important; }}
    /* 処理中は画面上部に細いバーを流す（モダンなページ遷移の見せ方）。
       Streamlit は実行中 .stApp に data-test-script-state="running" を付ける。
       0.25秒たっても終わらないときだけ出す（すぐ終わる再描画でチラつかせない）。 */
    .stApp::before{{
      content:""; position:fixed; top:0; left:0; right:0; height:4px; z-index:2147483647;
      background:linear-gradient(90deg,transparent 0%,#E8386A 35%,#F59BB5 50%,#E8386A 65%,transparent 100%);
      background-size:45% 100%; background-repeat:no-repeat;
      opacity:0; pointer-events:none;
    }}
    /* 上部のバーは出さない（2026-12-09 利用者の判断。中央の「読み込み中…」で足りる）。
       戻すときは下の1行を有効にする。
       .stApp[data-test-script-state="running"]::before{{ animation: vb-bar-in .2s ease .25s forwards, vb-bar-run 1.1s cubic-bezier(.4,0,.2,1) .25s infinite; }} */
    /* バーだけだと気づきにくい（2026-12-09）。0.35秒を超えたら、画面上部の中央に
       「読み込み中…」の札（回る印つき）も出す。札は下の .vb-loading（本物の要素）。 */
    .vb-loading{{
      position:fixed; top:14px; left:50%; transform:translateX(-50%); z-index:2147483647;
      pointer-events:none; opacity:0; display:flex; align-items:center; gap:10px;
      padding:8px 18px 8px 14px; border-radius:999px; background:rgba(27,35,51,.92);
      color:#fff; font:700 13px/1.2 'Noto Sans JP',sans-serif; letter-spacing:.04em;
      box-shadow:0 6px 20px rgba(20,30,40,.22);
    }}
    .vb-loading i{{ width:14px; height:14px; border-radius:50%; flex:none;
      border:2.5px solid rgba(255,255,255,.35); border-top-color:#E8386A;
      animation: vb-rot2 .8s linear infinite; }}
    .stApp[data-test-script-state="running"] .vb-loading{{ animation: vb-bar-in .18s ease .35s forwards; }}
    @keyframes vb-rot2{{ to{{ transform:rotate(360deg); }} }}
    @keyframes vb-bar-in{{ to{{ opacity:1; }} }}
    @keyframes vb-bar-run{{ 0%{{ background-position:-45% 0; }} 100%{{ background-position:145% 0; }} }}
    /* 画面が切り替わったときは、新しい中身をふわっと出す。
       Streamlit は同じ位置・同じ種類の要素を使い回すので、アニメーションが
       走るのは新しく現れた要素だけ（ボタンを押すたびに全体が揺れたりはしない）。 */
    [data-testid="stMainBlockContainer"] [data-testid="stElementContainer"],
    [data-testid="stMainBlockContainer"] [data-testid="stLayoutWrapper"]{{
      animation: vb-in .32s ease-out both;
    }}
    /* 透明度だけを変える。transform を使うと、その間だけ中の position:fixed
       （フッター・分析中のローディング）が親の箱基準になって位置がずれる。 */
    @keyframes vb-in{{ from{{ opacity:0; }} to{{ opacity:1; }} }}
    @media (prefers-reduced-motion: reduce){{
      .stApp[data-test-script-state="running"]::before,
      [data-testid="stMainBlockContainer"] [data-testid="stElementContainer"],
      [data-testid="stMainBlockContainer"] [data-testid="stLayoutWrapper"]{{ animation:none !important; }}
    }}
    html, body, [class*="css"] {{
      font-family: 'Manrope', 'Noto Sans JP', system-ui, sans-serif !important;
      -webkit-font-smoothing: antialiased;
    }}
    .stApp, [data-testid="stAppViewContainer"] {{
      background-color: #F7F7F4 !important;
    }}
    [data-testid="stSidebar"] {{
      background-color: #FFFFFF !important;
      border-right: 1px solid #E9E8E2 !important;
    }}
    /* Metrics */
    [data-testid="metric-container"] {{
      background: #fff;
      border: 1px solid #E9E8E2;
      border-radius: 14px;
      padding: 18px 20px !important;
      box-shadow: 0 1px 2px rgba(20,30,40,.04), 0 6px 20px rgba(20,30,40,.04);
    }}
    [data-testid="metric-container"] > label {{
      color: #8A9098 !important;
      font-size: 12px !important;
      font-weight: 600 !important;
      letter-spacing: .03em;
    }}
    [data-testid="metric-container"] [data-testid="stMetricValue"] {{
      color: #16202B !important;
      font-weight: 800 !important;
    }}
    /* Primary button */
    .stButton > button[kind="primary"] {{
      background: {ACCENT} !important;
      border: none !important;
      border-radius: 11px !important;
      font-weight: 700 !important;
      box-shadow: 0 8px 18px rgba(20,30,40,.14) !important;
    }}
    .stButton > button[kind="primary"]:hover {{
      filter: brightness(1.08) !important;
    }}
    .stButton > button[kind="secondary"] {{
      border-color: #E4E3DD !important;
      border-radius: 10px !important;
      color: #16202B !important;
    }}
    .stButton > button[kind="secondary"]:hover {{
      border-color: #16202B !important;
    }}
    /* Download button */
    .stDownloadButton > button {{
      background: {ACCENT} !important;
      color: #fff !important;
      border: none !important;
      border-radius: 11px !important;
      font-weight: 700 !important;
      box-shadow: 0 8px 18px rgba(20,30,40,.14) !important;
    }}
    .stDownloadButton > button:hover {{ filter: brightness(1.08) !important; }}
    /* Inputs */
    .stTextInput input, .stTextArea textarea {{
      border-radius: 10px !important;
      border-color: #E4E3DD !important;
    }}
    /* Tabs */
    [data-testid="stTabs"] [role="tablist"] {{
      background: #F1F0EA;
      border-radius: 10px;
      padding: 3px;
      gap: 3px;
      border: none !important;
      border-bottom: none !important;
    }}
    [data-testid="stTabs"] [role="tab"] {{
      border-radius: 8px !important;
      font-weight: 600 !important;
      color: #5B6672 !important;
      border: none !important;
      background: transparent !important;
    }}
    [data-testid="stTabs"] [role="tab"][aria-selected="true"] {{
      background: #fff !important;
      color: #16202B !important;
      box-shadow: 0 1px 4px rgba(20,30,40,.10) !important;
    }}
    [data-testid="stTabs"] [role="tabpanel"] {{
      padding-top: 16px !important;
    }}
    /* Expanders */
    [data-testid="stExpander"] {{
      border: 1px solid #E9E8E2 !important;
      border-radius: 12px !important;
      background: #fff !important;
    }}
    /* Divider */
    hr {{ border-color: #E9E8E2 !important; margin: 18px 0 !important; }}
    /* Alert boxes */
    [data-testid="stAlert"] {{ border-radius: 10px !important; }}
    /* Dataframes */
    [data-testid="stDataFrame"] {{
      border-radius: 12px !important;
      overflow: hidden !important;
      border: 1px solid #E9E8E2 !important;
    }}
    /* Utility */
    .vb-step {{
      font-size: 11.5px; font-weight: 700; letter-spacing: .12em;
      color: {ACCENT}; margin-bottom: 6px; text-transform: uppercase;
    }}
    .vb-h1 {{
      font-size: clamp(22px, 3vw, 30px); font-weight: 800;
      letter-spacing: -.02em; color: #16202B; margin: 0 0 8px; line-height: 1.2;
    }}
    .vb-sub {{
      font-size: 15px; color: #5B6672; margin: 0; line-height: 1.6;
    }}
    /* Hero (analysis setup) */
    .vb-hero-title {{
      font-size: clamp(46px, 8vw, 88px); font-weight: 800; letter-spacing: -.03em;
      color: #16202B; text-align: center; margin: 0; line-height: 1.0;
    }}
    .vb-hero-sub {{
      font-size: clamp(13px, 1.6vw, 16px); color: #8A9098; text-align: center;
      margin: 14px 0 0; line-height: 1.6;
    }}
    /* Search input — larger, pill-ish, centered feel */
    .vb-search .stTextInput input {{
      height: 58px !important; font-size: 17px !important;
      border-radius: 15px !important; border: 1.5px solid #E4E3DD !important;
      padding-left: 46px !important; background: #fff !important;
      box-shadow: 0 1px 2px rgba(20,30,40,.04), 0 12px 30px rgba(20,30,40,.05) !important;
    }}
    .vb-search .stTextInput input:focus {{
      border-color: {ACCENT} !important; box-shadow: 0 0 0 4px {ACCENT_RING} !important;
    }}
    .vb-search {{ position: relative; }}
    .vb-search::before {{
      content: "🔍"; position: absolute; left: 16px; top: 40px; z-index: 5;
      font-size: 16px; opacity: .55; pointer-events: none;
    }}
    /* Suggestion rows rendered as secondary buttons */
    .vb-suggest .stButton > button {{
      text-align: left !important; justify-content: flex-start !important;
      border: 1px solid #EEEDE7 !important; background: #fff !important;
      border-radius: 12px !important; padding: 12px 16px !important;
      font-weight: 600 !important; color: #16202B !important;
      box-shadow: 0 1px 2px rgba(20,30,40,.03) !important;
    }}
    .vb-suggest .stButton > button:hover {{
      background: #F7F3F6 !important; border-color: {ACCENT} !important;
    }}
    /* Loading card */
    @keyframes vb-spin {{ to {{ transform: rotate(360deg); }} }}
    .vb-load-card {{
      max-width: 460px; margin: 40px auto; background: #fff;
      border: 1px solid #E9E8E2; border-radius: 22px; padding: 32px 34px;
      box-shadow: 0 1px 2px rgba(20,30,40,.04), 0 24px 60px rgba(20,30,40,.10);
    }}
    .vb-load-title {{ font-size: 22px; font-weight: 800; color: #16202B; margin: 0; }}
    .vb-load-sub {{ font-size: 13px; color: #8A9098; margin: 4px 0 22px; }}
    .vb-step-row {{ display: flex; align-items: center; gap: 14px; padding: 9px 0; }}
    .vb-step-done {{
      width: 28px; height: 28px; border-radius: 50%; background: {ACCENT};
      color: #fff; display: flex; align-items: center; justify-content: center;
      font-size: 14px; flex: none;
    }}
    .vb-step-active {{
      width: 24px; height: 24px; border-radius: 50%; border: 3px solid {ACCENT_RING};
      border-top-color: {ACCENT}; animation: vb-spin .8s linear infinite; flex: none;
      margin: 2px;
    }}
    .vb-step-todo {{
      width: 26px; height: 26px; border-radius: 50%; border: 2px solid #E4E3DD;
      flex: none; margin: 1px;
    }}
    .vb-step-label {{ font-size: 15px; font-weight: 700; color: #16202B; }}
    .vb-step-label-todo {{ font-size: 15px; font-weight: 600; color: #C5C4BC; }}
    /* 札の入れ物は流れから外す（縦の隙間を取らせない） */
    [data-testid="stElementContainer"]:has(.vb-loading){{ position:absolute !important; animation:none !important; z-index:2147483647; }}
    /* 全画面のローディング（分析中のカード）は「ふわっと出す」の対象から外し、
       入れ物ごと一番上に置く。アニメーション中は半透明になり、重なり順も下がって
       前の画面が上に見えていた（2026-12-09） */
    [data-testid="stElementContainer"]:has(.vb-load-card){{
      animation:none !important; position:relative; z-index:2147483000; }}
    </style>
    <div class="vb-loading" aria-hidden="true"><i></i>読み込み中…</div>
    """)

