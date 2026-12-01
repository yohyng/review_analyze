"""画像書き出し（1ページ＝1画像の PPTX・PDF）。

守ること:
  - PDF に**再圧縮せず**埋め込む（以前は JPEG に再圧縮され文字がにじんだ）
  - ページの大きさは 16:9（13.333 × 7.5 インチ）
  - ブラウザが無い環境では available() が False（画面に出さない）
ブラウザで描く部分はここでは動かさない（重いので）。
"""
from __future__ import annotations

import pytest
from PIL import Image

from src import image_export as ie


def _pngs(tmp_path, n=2):
    out = []
    for i in range(n):
        p = tmp_path / f"{i:02d}.png"
        Image.new("RGB", (320, 180), (232, 56, 106)).quantize(colors=256).save(p)
        out.append(p)
    return out


def test_pdf_embeds_png_without_jpeg(tmp_path):
    pytest.importorskip("img2pdf")
    pdf = ie.build_pdf(_pngs(tmp_path), tmp_path / "a.pdf")
    raw = pdf.read_bytes()
    assert b"/DCTDecode" not in raw          # JPEG で再圧縮していない
    assert b"/FlateDecode" in raw            # PNG のまま（可逆）
    assert raw.count(b"/MediaBox") == 2        # 1画像＝1ページ


def test_pdf_page_is_16_by_9(tmp_path):
    pytest.importorskip("img2pdf")
    pdf = ie.build_pdf(_pngs(tmp_path, 1), tmp_path / "a.pdf")
    import re
    box = re.search(rb"/MediaBox \[\s*([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)", pdf.read_bytes())
    w, h = float(box.group(3)), float(box.group(4))
    assert abs(w / h - 16 / 9) < 0.01
    assert abs(w - 13.3333 * 72) < 1


def test_pptx_has_one_full_slide_image_per_page(tmp_path):
    from pptx import Presentation
    path = ie.build_pptx(_pngs(tmp_path, 3), tmp_path / "a.pptx")
    prs = Presentation(path)
    assert len(prs.slides) == 3
    sh = prs.slides[0].shapes[0]
    assert sh.width == prs.slide_width and sh.height == prs.slide_height


def test_not_available_without_a_browser(monkeypatch):
    monkeypatch.setattr(ie, "_chromium_path", lambda: None)
    assert ie.available() is False


def test_standard_quality_settings():
    """標準の画質。黙って下げないこと（10MB 以内で最大の画質として決めた）。"""
    assert ie.SCALE == 4 and ie.COLORS == 256
