# -*- coding: utf-8 -*-
"""レポートを 画像PPTX / PDF / 画像 で書き出す。

HTML を正とし、1ページ＝1画像にする。フォント置換も折り返しのズレも起きない。
"""
import sys, subprocess
sys.path.insert(0, "/home/user/review_analyze")
sys.path.insert(0, "/home/user/review_analyze/scripts/nagoya")
from pathlib import Path
from src import db, topic_score, preview, slides, scoring, discussion
import nagoya_texts

SCR = Path("/tmp/claude-0/-home-user-review-analyze/7c50c4d7-75ad-5183-b04f-e70d0b53634e/scratchpad")
OUT = SCR / "out"; OUT.mkdir(exist_ok=True)
PNG = OUT / "png"; PNG.mkdir(exist_ok=True)
SCALE = 4                       # 6400px 幅。PDF 全体で 10MB 以内を目安（2026-12-01）

TARGET = "名古屋市科学館"
PEERS = ["名古屋市美術館", "でんきの科学館", "トヨタ産業技術記念館",
         "JR東海　リニア・鉄道館", "名古屋港水族館"]

conn = db.get_conn(); db.init_db(conn)

# ── 日本語以外の口コミを和訳してから集計する（アプリの分析と同じ順番）─── #
#   言語の判定は通信しないので常に通す。和訳はキーがあるときだけ。
from src import translate, llm
_key = llm.get_api_key()
_tr = translate.run(conn, _key or "", facility_name=[TARGET] + PEERS)
print(f"和訳: 判定 {_tr.scanned} 件 / 訳が必要 {_tr.needed} 件 / 訳した {_tr.translated} 件"
      + ("" if _key else "（キーが無いので和訳は未実施）"))

names = [r["name"] for r in conn.execute("SELECT name FROM facility").fetchall()]
matrix = {n: topic_score.analyze_facility(conn, n) for n in names}
for n in names:
    fid = conn.execute("SELECT id FROM facility WHERE name=?", (n,)).fetchone()["id"]
    scoring.compute_and_store(conn, fid)

b = preview.build_bundle(conn, TARGET, matrix, None, None, peers_override=PEERS)

# ── 手書きの文章は「上書き」として重ねる ───────────────────────────── #
#   以前はここで slide_summaries を丸ごと差し替えていた。そのため
#   アプリ側の生成経路が壊れていても（実際、保存した文章の半分が画面まで
#   届いていなかった）この資料では気づけなかった。
#   **DBに生成済みの文章があればそれを土台にし、手書きはページ単位で
#   上に重ねる。** 手書きを外せば生成結果がそのまま出る。
b["slide_summaries"] = {**preview._slide_summaries(conn, TARGET),
                        **nagoya_texts.SUMMARIES}
_a = discussion.apply_llm_result(b.get("issues") or [], nagoya_texts.DISCUSSION)
if _a:
    b["actions"] = _a

_gen = set(preview._slide_summaries(conn, TARGET))
print(f"文章: 生成済み {len(_gen)} 枚 / 手書き上書き {len(nagoya_texts.SUMMARIES)} 枚")

# ── 20261127版の構成・ページ名・新しいページの中身 ─────────────────── #
for _k, _v in nagoya_texts.DECK.items():
    b[_k] = _v
# APPENDIX：施設ごとの件数（並びは対象 → 比較5施設）
_cnt = {r[0]: r[1] for r in conn.execute(
    "SELECT f.name, COUNT(*) FROM review r JOIN facility f ON f.id=r.facility_id "
    "GROUP BY f.name")}
b["facility_counts"] = [(n.replace("　", " "), _cnt.get(n, 0)) for n in [TARGET] + PEERS]

html_list = slides.deck(b, detail=True)
print(f"スライド {len(html_list)} 枚")

# 1枚ずつ独立した HTML にする（まとめて開くと重い＆切り出しがずれる）
pages = []
for i, h in enumerate(html_list, 1):
    p = OUT / f"page_{i:02d}.html"
    p.write_text(
        '<!doctype html><html lang="ja"><meta charset="utf-8">'
        '<link href="https://fonts.googleapis.com/css2?family=Noto+Sans+JP:wght@400;700;800&display=swap" rel="stylesheet">'
        '<style>*{box-sizing:border-box}html,body{margin:0;padding:0;background:#fff;'
        'width:1600px;font-family:"Noto Sans CJK JP",sans-serif}</style>'
        + slides.TOOLTIP_CSS + h, encoding="utf-8")
    pages.append(p)

from playwright.sync_api import sync_playwright
with sync_playwright() as pw:
    br = pw.chromium.launch(
        executable_path="/opt/pw-browsers/chromium-1243/chrome-linux64/chrome",
        args=["--no-sandbox"])
    pg = br.new_page(viewport={"width": 1600, "height": 900},
                     device_scale_factor=SCALE)
    for i, p in enumerate(pages, 1):
        pg.goto(f"file://{p}")
        pg.wait_for_timeout(2600)
        pg.locator(".vb-cv").first.screenshot(path=str(PNG / f"{i:02d}.png"))
        print(f"  {i:2d}/{len(pages)}")
    br.close()

# ── 256色に減色（PPTX・PDF 共通）─────────────────────────────── #
#   スライドはほぼ単色の面と文字なので、256色で見た目は変わらない
#   （元画像と並べて確認済み。文字の縁もそのまま）。容量は約4割になり、
#   そのぶん解像度を上げられる。JPEG と違い、文字の周りにノイズが出ない。
from PIL import Image as _Im
for i in range(1, len(pages) + 1):
    _f = PNG / f"{i:02d}.png"
    _Im.open(_f).convert("RGB").quantize(
        colors=256, method=_Im.Quantize.MEDIANCUT,
        dither=_Im.Dither.NONE).save(_f, optimize=True)

# ── 画像PPTX ──────────────────────────────────────────────────── #
from pptx import Presentation
from pptx.util import Emu
EMU_IN = 914400
prs = Presentation()
prs.slide_width = Emu(int(13.3333 * EMU_IN))
prs.slide_height = Emu(int(7.5 * EMU_IN))
for i in range(1, len(pages) + 1):
    sl = prs.slides.add_slide(prs.slide_layouts[6])
    sl.shapes.add_picture(str(PNG / f"{i:02d}.png"), 0, 0,
                          width=prs.slide_width, height=prs.slide_height)
pptx = OUT / "VoiceBAUM_名古屋市科学館.pptx"
prs.save(pptx)

# ── PDF（画像から。PPTX と完全に同じ絵になる）─────────────────── #
#   **PNG をそのまま（可逆で）埋め込む。** 以前は PIL で保存していて、
#   各ページが JPEG に再圧縮され、文字がにじんでいた（2026-12-01）。
#   ページの大きさは 16:9 の 13.333 × 7.5 インチ（PPTX と同じ）。
import img2pdf
from PIL import Image
pngs = [str(PNG / f"{i:02d}.png") for i in range(1, len(pages) + 1)]
pdf = OUT / "VoiceBAUM_名古屋市科学館.pdf"
layout = img2pdf.get_layout_fun((img2pdf.in_to_pt(13.3333), img2pdf.in_to_pt(7.5)))
pdf.write_bytes(img2pdf.convert(pngs, layout_fun=layout))

import os
print(f"\nPPTX {os.path.getsize(pptx)/1024/1024:.1f} MB  {pptx.name}")
print(f"PDF  {os.path.getsize(pdf)/1024/1024:.1f} MB  {pdf.name}")
