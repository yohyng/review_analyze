"""資料を「1ページ＝1枚の画像」で書き出す（画像PPTX・PDF）。

2026-12-01 にこの形を標準にした。理由:
  - PPTX をそのまま渡すと、開く環境のフォントで崩れる・手で直される
  - HTML を正とし、ブラウザで描いた絵をそのまま渡せば、どこで開いても同じ

画質の決め方（名古屋市科学館の13枚で実測）:
  - 4倍（横 6,400px、スライド寸法で約480dpi）
  - 256色に減色した PNG を、PDF には**再圧縮せずに**埋め込む
    （以前は PIL で PDF を作っていて、各ページが JPEG に強く再圧縮され
     文字がにじんだ。256色は元画像と並べて見分けがつかない）
  - 13枚で PDF 約6MB。10MB 以内を目安にしている

**ブラウザ（Chromium）が要る。** 無い環境では available() が False を返し、
画面には出さない。
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

SCALE = 4                       # 横 1600px の描画を4倍 → 6,400px
VIEW_W, VIEW_H = 1600, 900
COLORS = 256
SLIDE_IN = (13.3333, 7.5)       # 16:9。PPTX の既定と同じ

# 書き出しの見た目を揃えるための最小限の CSS。和文は Noto Sans CJK JP。
_PAGE_HEAD = (
    '<!doctype html><html lang="ja"><meta charset="utf-8">'
    '<style>*{box-sizing:border-box}html,body{margin:0;padding:0;'
    'background:#fff;width:1600px;font-family:"Noto Sans CJK JP",sans-serif}'
    '</style>'
)


def _chromium_path() -> str | None:
    """使えるブラウザの場所。環境変数 → 既知の場所 → PATH の順。"""
    cands = [os.environ.get("VOICEBAUM_CHROMIUM", ""),
             "/opt/pw-browsers/chromium-1243/chrome-linux64/chrome",
             "/usr/bin/chromium", "/usr/bin/chromium-browser"]
    for c in cands:
        if c and Path(c).exists():
            return c
    for name in ("chromium", "chromium-browser", "google-chrome"):
        w = shutil.which(name)
        if w:
            return w
    return None


def available() -> bool:
    """この環境で画像書き出しができるか。**通信もブラウザ起動もしない。**"""
    try:
        import playwright  # noqa: F401
        import img2pdf  # noqa: F401
    except Exception:
        return False
    return _chromium_path() is not None


def render_pngs(pages: list[str], out_dir: Path, *, scale: int = SCALE,
                extra_css: str = "", progress_cb=None) -> list[Path]:
    """スライドの HTML を1枚ずつ PNG にする（256色・可逆）。"""
    from PIL import Image
    from playwright.sync_api import sync_playwright

    out_dir.mkdir(parents=True, exist_ok=True)
    pngs: list[Path] = []
    with sync_playwright() as pw:
        br = pw.chromium.launch(executable_path=_chromium_path(),
                                args=["--no-sandbox"])
        pg = br.new_page(viewport={"width": VIEW_W, "height": VIEW_H},
                         device_scale_factor=scale)
        for i, h in enumerate(pages, 1):
            if progress_cb:
                progress_cb(i, len(pages))
            src = out_dir / f"page_{i:02d}.html"
            src.write_text(_PAGE_HEAD + extra_css + h, encoding="utf-8")
            pg.goto(f"file://{src}")
            pg.wait_for_timeout(400)        # Web フォントと SVG の描画待ち
            png = out_dir / f"{i:02d}.png"
            pg.locator(".vb-cv").first.screenshot(path=str(png))
            # スライドはほぼ単色の面と文字。256色で見た目は変わらず約4割になる。
            Image.open(png).convert("RGB").quantize(
                colors=COLORS, method=Image.Quantize.MEDIANCUT,
                dither=Image.Dither.NONE).save(png, optimize=True)
            pngs.append(png)
        br.close()
    return pngs


def build_pptx(pngs: list[Path], path: Path) -> Path:
    """1ページ＝1画像の PPTX。編集されにくく、どこで開いても同じ絵になる。"""
    from pptx import Presentation
    from pptx.util import Emu

    emu = 914400
    prs = Presentation()
    prs.slide_width = Emu(int(SLIDE_IN[0] * emu))
    prs.slide_height = Emu(int(SLIDE_IN[1] * emu))
    for f in pngs:
        sl = prs.slides.add_slide(prs.slide_layouts[6])
        sl.shapes.add_picture(str(f), 0, 0, width=prs.slide_width,
                              height=prs.slide_height)
    prs.save(path)
    return path


def build_pdf(pngs: list[Path], path: Path) -> Path:
    """PNG を**再圧縮せずに**埋め込んだ PDF。"""
    import img2pdf

    layout = img2pdf.get_layout_fun((img2pdf.in_to_pt(SLIDE_IN[0]),
                                     img2pdf.in_to_pt(SLIDE_IN[1])))
    path.write_bytes(img2pdf.convert([str(f) for f in pngs], layout_fun=layout))
    return path


def export(pages: list[str], out_dir: Path, stem: str, *,
           scale: int = SCALE, extra_css: str = "",
           progress_cb=None) -> tuple[Path, Path]:
    """画像PPTXと PDF をまとめて作る。戻り値は (pptx, pdf)。"""
    pngs = render_pngs(pages, out_dir / "png", scale=scale,
                       extra_css=extra_css, progress_cb=progress_cb)
    return (build_pptx(pngs, out_dir / f"{stem}.pptx"),
            build_pdf(pngs, out_dir / f"{stem}.pdf"))
