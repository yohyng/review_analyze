"""施設選択画面（2026-12 の画面案を本番化したもの）。

    1 分析する施設   検索欄＋サンプル3枚 → 選ぶと上に1枚のカードとしてはまる
    2 比べる施設     5つの枠＋検索欄＋サンプル6枚（選んだぶんだけ減る）
    フッター         施設数・口コミ合計 ／ 口コミだけをダウンロード ／ 分析する

**レイアウトを動かさない**のが設計の芯。1 の中身は高さ固定、2 のサンプルは
減った分を見えない箱で埋め、フッターは画面下に貼りつけてある。選ぶたびに
下の段がガクッと動くのが一番気になる、という指摘（2026-12-01〜02）から。

カード全体を押せるようにするため、HTML のカードの上に透明な st.button を
重ねている（.vb-hit）。Streamlit のボタンには複数行の中身を入れられない。

口コミ未取得の施設（DB に名前だけある／KAIZODE にしか無い）は、これまでの
収集の道筋（analysis_mode の _kz_collect_section / _peer_add_panel）にそのまま
渡す。モックにあった「選んだ時点で件数を問い合わせ、フッターでまとめて取得」は
まだ本番に入れていない。
"""
from __future__ import annotations

from html import escape

import streamlit as st

from src import facility_picker as fp
from src.ui import data
from src.ui.markup import html as _html

PINK = "#E8386A"
NAVY = "#17224B"
INK = "#1B2333"
SUB = "#5B6272"
LINE = "#DDE0E7"

TARGET_BOX_H = 330        # 1 の中身の高さ（選ぶ前も後も同じ）
PEER_CARD_H = 150         # 2 のサンプルカードの高さ
SLOT_H = 196              # 2 の枠の高さ

CSS = f"""
<style>
/* 画面案（モック）と同じ書体・地色。Streamlit 既定の書体だと詰まって見えた */
@import url('https://fonts.googleapis.com/css2?family=Noto+Sans+JP:wght@400;500;700;800&display=swap');
.stApp,[data-testid="stAppViewContainer"],[data-testid="stMain"]{{background:#F4F5F8!important}}
.stApp,.stApp p,.stApp div,.stApp input,.stApp button,.stApp label{{
  font-family:'Noto Sans JP',sans-serif!important}}
[data-testid="stMainBlockContainer"]{{padding-top:0!important;padding-bottom:140px!important;
  max-width:1440px!important}}
[data-testid="stHeader"]{{display:none!important}}
/* 検索窓（モック：白・細い枠・角丸10px・16px） */
.stApp div[data-testid="stTextInput"] div[data-baseweb="input"]{{background:#fff!important;
  border:1px solid #C9CDD6!important;border-radius:10px!important}}
.stApp div[data-testid="stTextInput"] div[data-baseweb="input"]:focus-within{{
  border-color:{PINK}!important;box-shadow:0 0 0 2px rgba(232,56,106,.25)!important}}
.stApp div[data-testid="stTextInput"] div[data-baseweb="base-input"]{{background:transparent!important}}
.stApp div[data-testid="stTextInput"] input{{font-size:16px!important;padding:12px 14px!important;
  background:transparent!important}}
.block-container{{padding-top:0!important;padding-bottom:140px!important;max-width:1440px!important}}
.vb-sec{{display:flex;align-items:center;gap:12px;margin:18px 0 10px}}
.vb-num{{width:28px;height:28px;border-radius:50%;color:#fff;font-weight:800;
  display:inline-flex;align-items:center;justify-content:center;font-size:14px}}
.vb-h{{margin:0;font-size:22px;font-weight:800;color:{INK};line-height:1.3}}
.vb-card{{background:#fff;border:1px solid {LINE};border-radius:12px;padding:14px 16px;
  display:flex;flex-direction:column;gap:10px;box-sizing:border-box;color:{INK}}}
.vb-name{{font-weight:800;line-height:1.35}}
.vb-badge{{flex:none;align-self:flex-start;font-size:11px;font-weight:700;padding:2px 8px;
  border-radius:999px;white-space:nowrap;border:1.5px solid {NAVY};box-sizing:border-box}}
.vb-badge.have{{background:{NAVY};color:#fff}}
.vb-badge.can{{background:#fff;color:{NAVY}}}
.vb-stats{{display:flex;gap:20px;flex-wrap:wrap}}
.vb-k{{font-size:11px;color:{SUB}}}
.vb-v{{font-size:20px;font-weight:800;color:{NAVY}}}
.vb-p{{font-size:12px;font-weight:700;margin-top:5px}}
/* カード全体を押せるように、透明なボタンをカードの上に重ねる。
   key 付きのウィジェットは要素の器に st-key-<key> が付くので、器ごと重ねる */
[class*="st-key-vbhit_"]{{position:relative}}
[class*="st-key-t_btn_"],[class*="st-key-p_btn_"]{{position:absolute!important;inset:0;z-index:2}}
/* 器だけ広げても、中の stButton／ツールチップの入れ物／button が小さいままだと
   クリックは器の空き地に落ちて何も起きない（2026-12-07 実際に選べなかった）。
   中の要素を全部カードの大きさに広げる */
[class*="st-key-t_btn_"] *,[class*="st-key-p_btn_"] *{{width:100%!important;height:100%!important;max-width:none!important}}
[class*="st-key-t_btn_"] button,[class*="st-key-p_btn_"] button{{opacity:0;cursor:pointer;margin:0;padding:0}}
[class*="st-key-vbhit_"]:hover .vb-card{{border-color:{PINK};box-shadow:0 2px 10px rgba(232,56,106,.15)}}
/* × ボタンはカードの右上に置く */
[class*="st-key-vbx_"]{{position:relative}}
.st-key-vb_clear_target,[class*="st-key-vb_rm_"]{{position:absolute!important;top:4px;right:4px;z-index:3;width:auto!important}}
.st-key-vb_clear_target button,[class*="st-key-vb_rm_"] button{{background:transparent!important;border:0!important;
  color:{SUB}!important;font-size:20px!important;min-height:36px;padding:0 10px!important;box-shadow:none!important}}
/* フッターは画面の下に貼りつける */
.st-key-vb_footer{{position:fixed;left:0;right:0;bottom:0;z-index:50;background:#fff;
  border-top:1px solid {LINE};box-shadow:0 -4px 16px rgba(20,30,40,.06);padding:12px 24px}}
.st-key-vb_footer > div{{max-width:1440px;margin:0 auto}}
/* 画面の中の主ボタン（取得する等）も旧画面の紫ではなくピンクに揃える */
[data-testid="stMainBlockContainer"] [data-testid="stBaseButton-primary"]{{
  background:{PINK}!important;border-color:{PINK}!important;box-shadow:none!important}}
.st-key-vb_run button{{background:{PINK}!important;border-color:{PINK}!important;min-height:48px}}
.st-key-vb_run button p{{color:#fff!important;font-weight:800!important;font-size:16px!important}}
.st-key-vb_dl button p{{color:{NAVY}!important;font-weight:700!important;font-size:15px!important}}
.st-key-vb_run button:disabled{{background:#C9CDD6!important;border-color:#C9CDD6!important}}
.st-key-vb_dl button{{background:#fff!important;color:{NAVY}!important;border:1.5px solid {NAVY}!important;
  font-weight:700!important;min-height:48px}}
</style>
"""


# ── 状態の書き換え（on_click で呼ぶ。押した回の描画で新しい値が見える）── #

def _pick_target(name: str) -> None:
    st.session_state["an_target"] = name
    st.session_state["an_peers"] = [p for p in (st.session_state.get("an_peers") or [])
                                    if p != name]
    st.session_state.pop("an_search", None)


def _clear_target() -> None:
    st.session_state["an_target"] = None
    st.session_state.pop("an_search", None)


def _add_peer(name: str) -> None:
    peers = list(st.session_state.get("an_peers") or [])
    if name not in peers and len(peers) < fp.MAX_PEERS:
        peers.append(name)
    st.session_state["an_peers"] = peers
    st.session_state.pop("an_psearch", None)


def _remove_peer(name: str) -> None:
    st.session_state["an_peers"] = [p for p in (st.session_state.get("an_peers") or [])
                                    if p != name]


def _run() -> None:
    # 比べるのは「選んだ施設だけ」。市場全体との比較は 2026-11-30 から画面に出していない。
    st.session_state["an_analysis_type"] = "competitor"
    st.session_state["an_mode"] = "compare" if st.session_state.get("an_peers") else "single"
    st.session_state["an_axis_label"] = "比較施設の平均"
    st.session_state["an_screen"] = "running"


# ── 部品 ────────────────────────────────────────────────────────────── #

def _badge(c: fp.Card) -> str:
    if c.collected:
        return '<span class="vb-badge have">口コミ取得済み</span>'
    return '<span class="vb-badge can">口コミ未取得</span>'


def card_html(c: fp.Card, *, size: str = "m", height: int | None = None,
              estimate: int | None = None) -> str:
    """候補カード（m）・選んだカード（l）・2 の枠のカード（s）の中身。"""
    h = f"height:{height}px;overflow:hidden;" if height else ""
    def stat(k, v, fs):
        return (f'<div><div class="vb-k">{k}</div>'
                f'<div class="vb-v" style="font-size:{fs}px">{v}</div></div>')
    period = (f'<div><div class="vb-k">期間</div>'
              f'<div class="vb-p">{escape(c.period_label)}</div></div>')
    if size == "s":
        # 枠は幅が狭い（5列）。バッジは名前の下、3項目は詰めて横に並べる
        return (f'<div class="vb-card" style="{h}gap:6px;padding:12px">'
                f'<div class="vb-name" style="flex:none;font-size:14px;padding-right:22px;'
                f'display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden">'
                f'{escape(c.name)}</div>{_badge(c)}'
                '<div style="margin-top:auto;display:grid;grid-template-columns:1fr 1fr;gap:2px 6px">'
                + stat("口コミ", c.count_label, 15) + stat("平均★", c.rating_label, 15)
                + f'<div style="grid-column:1/3"><div class="vb-k">期間</div>'
                f'<div style="font-size:11px;font-weight:700">{escape(c.period_label)}</div></div>'
                '</div></div>')
    if size == "l":
        cnt = (stat("口コミ", f"約{estimate:,}", 24)[:-6]
               + f'<div style="font-size:11px;color:{SUB}">取得前の見込み</div></div>'
               if estimate else stat("口コミ", c.count_label, 24))
        return (f'<div class="vb-card" style="border:2px solid {PINK};padding:18px 22px">'
                f'<div style="padding-right:40px">{_badge(c)}'
                f'<div class="vb-name" style="font-size:22px;margin-top:6px">{escape(c.name)}</div></div>'
                f'<div class="vb-stats" style="gap:32px;border-top:1px solid #EDEFF3;padding-top:12px">'
                + cnt + stat("平均★", c.rating_label, 24) + period
                + '</div></div>')
    return (f'<div class="vb-card" style="{h}">'
            '<div style="display:flex;justify-content:space-between;gap:8px;align-items:flex-start">'
            f'<div class="vb-name" style="font-size:16px">{escape(c.name)}</div>{_badge(c)}</div>'
            '<div class="vb-stats" style="margin-top:auto">'
            + stat("口コミ", c.count_label, 20) + stat("平均★", c.rating_label, 20) + period
            + '</div></div>')


def _section(num: str, title: str, color: str, right: str = "") -> None:
    _html(f'<div class="vb-sec"><span class="vb-num" style="background:{color}">{num}</span>'
          f'<div class="vb-h">{escape(title)}</div>'
          f'<span style="margin-left:auto;font-size:14px;font-weight:800;color:{NAVY}">'
          f'{escape(right)}</span></div>')


def _pick_grid(cards: dict, names: list[str], *, cols: int, key: str, on_pick,
               height: int | None = None, pad_to: int = 0, disabled: bool = False) -> None:
    """押せるカードの並び。pad_to まで見えない箱で埋めて高さを保つ。"""
    cells = list(names) + [None] * max(0, pad_to - len(names))
    for i in range(0, len(cells), cols):
        row = st.columns(cols)
        for col, name in zip(row, cells[i:i + cols]):
            with col:
                if name is None:
                    _html(f'<div style="height:{height or 0}px"></div>')
                    continue
                with st.container(key=f"vbhit_{key}_{cells.index(name)}"):
                    _html(card_html(cards[name], height=height))
                    st.button(name, key=f"{key}_btn_{name}", on_click=on_pick,
                              args=(name,), disabled=disabled,
                              help=None, width="stretch")


# ── 口コミ未取得の候補（KAIZODE の発注済み・Google マップ）──────────── #

@st.cache_data(ttl=300, show_spinner=False)
def _kz_datasets(api_key: str) -> list:
    """KAIZODE のデータセット一覧（無料）。5分ごとに取り直す。"""
    from src import kaizode  # noqa: PLC0415
    try:
        return kaizode.KaizodeClient(api_key=api_key).list_datasets()
    except Exception:
        return []


@st.cache_data(ttl=1800, show_spinner=False, max_entries=64)
def _google(query: str, api_key: str) -> list:
    """Google Places で施設を探す（Enter を押したときだけ・同じ言葉は30分覚える）。

    件数と★も取る（Text Search の上の SKU。月1,000回まで無料、以降は1,000回
    あたり約$35）。件数は「取得できそうな口コミの数」の目安として出す。
    """
    from dataclasses import asdict  # noqa: PLC0415

    from src import places  # noqa: PLC0415
    try:
        return [asdict(c) | {"maps_url": c.maps_url}
                for c in places.search_candidates(fp.google_query(query), api_key, limit=10)]
    except Exception:
        return []


def _externals(query: str, cards: dict, exclude=()) -> list:
    """DB に無い候補（KAIZODE → Google の順）。キーが無い方は飛ばす。"""
    from src import places  # noqa: PLC0415
    from src.ui import analysis_mode as am  # noqa: PLC0415
    kz = am._resolve_kaizode_key()
    gk = places.get_api_key()
    return fp.external_candidates(
        query, cards,
        _kz_datasets(kz) if kz else [],
        _google(query, gk) if gk else [],
        exclude=exclude)


def _register(e: fp.External) -> str:
    """候補を施設として登録し（口コミ0件）、Google の場所と件数を覚えておく。

    場所（place_id・URL）は取得の発注に使う。件数は取得前の見込みに使う。
    いずれも session_state だけで、DB には place_id 以外を保存しない（Google の規約）。
    """
    from dataclasses import asdict  # noqa: PLC0415

    from src import db  # noqa: PLC0415
    conn = data.get_conn()
    db.upsert_facility(conn, e.name)
    if e.place_id:
        try:
            db.set_place_id(conn, e.name, e.place_id)
        except Exception:
            pass
    st.session_state[f"an_ext::{e.name}"] = asdict(e)
    data.clear_list_caches()
    return e.name


def _pick_ext_target(e: fp.External) -> None:
    _pick_target(_register(e))


def _pick_ext_peer(e: fp.External) -> None:
    _add_peer(_register(e))


def ext_card_html(e: fp.External, height: int | None = None) -> str:
    """まだ口コミを取得していない候補のカード。件数は「取得前の見込み」。"""
    h = f"height:{height}px;overflow:hidden;" if height else ""
    src = "KAIZODE に発注済み" if e.source == "kaizode" else "Google マップ"
    area = (f'<div style="font-size:12px;color:{SUB};margin-top:2px">{escape(e.area)}</div>'
            if e.area else "")
    return (f'<div class="vb-card" style="{h}">'
            '<div style="display:flex;justify-content:space-between;gap:8px;align-items:flex-start">'
            f'<div><div class="vb-name" style="font-size:16px">{escape(e.name)}</div>{area}</div>'
            '<span class="vb-badge can">口コミ未取得</span></div>'
            '<div class="vb-stats" style="margin-top:auto">'
            f'<div><div class="vb-k">口コミ</div><div class="vb-v">{e.count_label}</div>'
            f'<div style="font-size:11px;color:{SUB}">取得前の見込み</div></div>'
            f'<div><div class="vb-k">平均★</div><div class="vb-v">{e.rating_label}</div></div>'
            f'<div><div class="vb-k">出どころ</div><div class="vb-p">{src}</div></div>'
            '</div></div>')


def _ext_grid(exts: list, *, cols: int, key: str, on_pick, height: int,
              disabled: bool = False) -> None:
    for i in range(0, len(exts), cols):
        row = st.columns(cols)
        for j, (col, e) in enumerate(zip(row, exts[i:i + cols])):
            with col:
                with st.container(key=f"vbhit_{key}x_{i + j}"):
                    _html(ext_card_html(e, height=height))
                    st.button(e.name, key=f"{key}_btn_x{i + j}_{e.name}", on_click=on_pick,
                              args=(e,), disabled=disabled, width="stretch")


def _sub(text: str) -> None:
    _html(f'<div style="font-size:13px;font-weight:700;color:{SUB};margin:10px 0 6px">'
          f'{escape(text)}</div>')


# ── 画面 ────────────────────────────────────────────────────────────── #

def render(conn, names: list[str]) -> None:
    from src.ui import analysis_mode as am     # 収集の道筋を借りる（循環 import を避けて中で読む）

    _html(CSS)
    cards = dict(data.picker_cards())
    for n in names:                            # 名前だけある施設も候補にする
        cards.setdefault(n, fp.Card(name=n, count=0, rating=None, oldest=None, newest=None))

    target = st.session_state.get("an_target")
    if target and target not in cards:
        target = None
    peers = [p for p in (st.session_state.get("an_peers") or []) if p in cards and p != target]
    st.session_state["an_peers"] = peers

    # ── 1 分析する施設 ───────────────────────────────────────────── #
    _section("1", "分析する施設", PINK)
    # 何も入れていない／選んだ後は高さ固定（2 の位置を動かさない）。
    # 検索したときだけ中身に合わせて伸ばす。固定のままだと、KAIZODE・Google の
    # 候補が枠の下に隠れて押せなかった（2026-12-09）。
    _searching = (not target) and bool((st.session_state.get("an_search") or "").strip())
    # 口コミ未取得の施設を選んだときも伸ばす（取得の判定とボタンが隠れる）
    _collecting = bool(target) and not cards[target].collected
    with st.container(height="content" if (_searching or _collecting) else TARGET_BOX_H,
                      border=False):
        if not target:
            q = st.text_input(
                "施設名", key="an_search", label_visibility="collapsed",
                placeholder="例：多摩六都科学館／タマロクトカガクカン／たまろくとかがくかん",
            ).strip()
            hits = fp.find(cards, q) if q else fp.samples(cards, fp.N_TARGET_SAMPLES)
            title = (f"「{q}」の候補" if q else "例えばこんな施設")
            _html(f'<div style="font-size:14px;font-weight:800;color:{NAVY};margin:2px 0 6px">'
                  f'{escape(title)}</div>')
            exts = []
            if q:
                with st.spinner("KAIZODE と Google マップでも探しています…"):
                    exts = _externals(q, cards)
            if hits:
                if exts:
                    _sub("口コミ取得済み")
                _pick_grid(cards, hits, cols=3, key="t", on_pick=_pick_target, height=150)
            if exts:
                _sub("まだ口コミを取得していない施設（選ぶと取得の手順に進みます）")
                _ext_grid(exts, cols=3, key="t", on_pick=_pick_ext_target, height=150)
            elif q and not hits:
                # DB に無い → これまでの「名前から KAIZODE / Google を引いて集める」へ
                from src import onboard, places
                plan = onboard.plan(conn, q, names=names, gmaps_key=places.get_api_key())
                am._onboard_panel(conn, plan, data.facility_meta())
        else:
            c = cards[target]
            with st.container(key="vbx_target"):
                _ext = st.session_state.get(f"an_ext::{target}") or {}
                if not c.collected and _ext.get("review_count"):
                    # 未取得なら Google で見えていた件数・★を「取得前の見込み」として出す
                    c = fp.Card(name=c.name, count=0, rating=_ext.get("rating"),
                                oldest=None, newest=None)
                    _html(card_html(c, size="l", estimate=int(_ext["review_count"])))
                else:
                    _html(card_html(c, size="l"))
                st.button("×", key="vb_clear_target", on_click=_clear_target,
                          help="この施設を外す")
            if not c.collected:
                # 取得の判定・ログイン・進捗は、これまでの収集の道筋がそのまま出す
                am._kz_collect_section(conn, target)

    # ── 2 比べる施設 ─────────────────────────────────────────────── #
    _section("2", "比べる施設", NAVY, f"{len(peers)} / {fp.MAX_PEERS}")
    slot_cols = st.columns(fp.MAX_PEERS)
    for i, col in enumerate(slot_cols):
        with col:
            if i < len(peers):
                with st.container(key=f"vbx_peer_{i}"):
                    _html(card_html(cards[peers[i]], size="s", height=SLOT_H))
                    st.button("×", key=f"vb_rm_{i}", on_click=_remove_peer,
                              args=(peers[i],), help="この施設を外す")
            else:
                _html(f'<div style="border:1.5px dashed #C9CDD6;border-radius:10px;'
                      f'height:{SLOT_H}px;display:flex;align-items:center;justify-content:center;'
                      f'font-size:12px;color:#8A90A0">空き</div>')

    full = len(peers) >= fp.MAX_PEERS
    no_target = not target
    _html('<div style="height:6px"></div>')
    pq = st.text_input(
        "比べる施設を探す", key="an_psearch", label_visibility="collapsed",
        placeholder="施設名を入れて Enter", disabled=no_target or full,
    ).strip()
    exclude = ([target] if target else []) + peers
    pexts: list = []
    if pq:
        plist = [n for n in fp.find(cards, pq, exclude=exclude) if cards[n].collected]
        hint = f"「{pq}」の候補"
        with st.spinner("KAIZODE と Google マップでも探しています…"):
            pexts = _externals(pq, cards, exclude=exclude)
    else:
        plist = fp.samples(cards, fp.N_PEER_SAMPLES, exclude=exclude)
        hint = "例えばこんな施設" if not full else " "
    _html(f'<div style="font-size:12px;color:{SUB};margin:2px 0 6px">{escape(hint)}</div>')
    _pick_grid(cards, plist, cols=2, key="p", on_pick=_add_peer, height=PEER_CARD_H,
               pad_to=0 if pq else fp.N_PEER_SAMPLES, disabled=no_target or full)
    if pexts:
        _sub("まだ口コミを取得していない施設（選ぶと枠に入り、下で取得できます）")
        _ext_grid(pexts, cols=2, key="p", on_pick=_pick_ext_peer, height=PEER_CARD_H,
                  disabled=no_target or full)

    # 枠に入っている口コミ未取得の施設は、ここで取得する（取得の判定・進捗は
    # 分析する施設と同じ道筋。取り込めても分析する施設は差し替えない）
    for p in [p for p in peers if not cards[p].collected]:
        with st.expander(f"「{p}」の口コミを取得する", expanded=True):
            am._kz_collect_section(conn, p, role="peer")

    # ── 生成AIのキー（secrets に無いときだけ。省略すると文章が空欄になる）── #
    from src import llm
    if not llm.get_api_key():
        with st.expander("Gemini API キー（文章の生成に使う・任意）", expanded=False):
            st.text_input("Gemini API キー", type="password", key="an_api_key",
                          label_visibility="collapsed",
                          help="省略すると、図表は出て文章だけ空欄になります。")

    # ── フッター ─────────────────────────────────────────────────── #
    s = fp.summary(cards, target, peers)
    ready = bool(target) and bool(peers) and not s["uncollected"]
    with st.container(key="vb_footer"):
        f1, f2, f3 = st.columns([3, 1.3, 1.3])
        with f1:
            note = ""
            if s["uncollected"]:
                note = (f'<div style="font-size:12px;color:{PINK};margin-top:2px">'
                        f'口コミ未取得：{escape("、".join(s["uncollected"]))}</div>')
            _html(f'<div style="font-size:13px;color:{SUB};padding-top:6px">'
                  f'施設 <b style="font-size:18px;color:{INK}">{s["facilities"]}</b>'
                  f'　口コミ合計 <b style="font-size:18px;color:{INK}">{s["reviews"]:,}</b> 件'
                  f'</div>{note}')
        chosen = ([target] if target else []) + peers
        collected = [n for n in chosen if cards[n].collected]
        with f2:
            if collected:
                st.download_button(
                    "口コミだけをダウンロード",
                    data=_csv_cached(tuple(collected), sum(cards[n].count for n in collected)),
                    file_name="reviews.csv", mime="text/csv",
                    key="vb_dl", width="stretch", on_click="ignore",
                )
        with f3:
            st.button("分析する", key="vb_run", width="stretch",
                      disabled=not ready, on_click=_run)


@st.cache_data(ttl=600, show_spinner=False, max_entries=8)
def _csv_cached(names: tuple, sig: int) -> bytes:
    """sig（口コミ件数の合計）が変われば作り直す。"""
    return fp.reviews_csv(data.get_conn(), list(names))
