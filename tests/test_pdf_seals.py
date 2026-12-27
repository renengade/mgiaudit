"""Tests for automatic red-seal detection and irreversible PDF seal clearing."""

from __future__ import annotations

import io

import pymupdf
import pytest

from mgiaudit import doc_mask


def _red_pixels(page: pymupdf.Page) -> int:
    red = doc_mask._render_red_mask(page, 100)
    return int(red.sum()) if red is not None else 0


def _make_seal_pdf(
    *, as_image: bool = False, color: tuple[float, float, float] = (0.85, 0.1, 0.2)
) -> bytes:
    seal_doc = pymupdf.open()
    seal_page = seal_doc.new_page(width=420, height=300)
    seal_page.draw_oval(pymupdf.Rect(120, 60, 260, 200), color=color, width=4)
    seal_page.insert_text(
        (148, 120),
        "合同专用章",
        fontname="china-s",
        fontsize=16,
        color=color,
    )
    seal_page.insert_text(
        (155, 155), "1230566", fontname="helv", fontsize=10, color=color
    )
    if not as_image:
        seal_page.insert_text(
            (20, 30), "供方（盖章）：", fontname="china-s", fontsize=12
        )
        data = seal_doc.tobytes()
        seal_doc.close()
        return data
    seal_png = seal_page.get_pixmap(dpi=150).tobytes("png")
    seal_doc.close()
    doc = pymupdf.open()
    page = doc.new_page(width=420, height=300)
    page.insert_text((20, 30), "供方（盖章）：", fontname="china-s", fontsize=12)
    page.insert_image(pymupdf.Rect(120, 60, 260, 200), stream=seal_png)
    data = doc.tobytes()
    doc.close()
    return data


@pytest.mark.parametrize("as_image", [False, True])
def test_auto_detect_red_seal_and_clear_whole_stamp(as_image: bool) -> None:
    data = _make_seal_pdf(as_image=as_image)
    before = pymupdf.open(stream=data, filetype="pdf")
    assert _red_pixels(before[0]) > 100
    before.close()

    result = doc_mask.mask_document(data, "pdf", [], "seal-salt", redact_seals=True)
    assert result["seals_removed"] >= 1
    assert result["seal_residual"] == 0
    assert result["total"] == 0

    out = pymupdf.open(stream=result["content"], filetype="pdf")
    try:
        assert _red_pixels(out[0]) == 0
        text = out[0].get_text("text")
        assert "合同专用章" not in text
        assert "供方" in text
    finally:
        out.close()


def test_inspect_reports_red_seals() -> None:
    data = _make_seal_pdf(as_image=True)
    info = doc_mask.inspect_document(
        data, "pdf", include_page_texts=False, include_seals=True
    )
    assert info["seal_count"] >= 1
    assert 1 in info["seal_pages"]
    assert info["seals"][0]["page"] == 1
    assert len(info["seals"][0]["bbox"]) == 4


def test_manual_seal_box_clears_non_red_stamp() -> None:
    data = _make_seal_pdf(color=(0.12, 0.25, 0.85))
    # Auto detection only covers red stamps; manual boxes handle blue/black ones.
    auto = doc_mask.mask_document(data, "pdf", [], "blue-auto", redact_seals=True)
    assert auto["seals_removed"] == 0
    out_auto = pymupdf.open(stream=auto["content"], filetype="pdf")
    try:
        assert _red_pixels(out_auto[0]) == 0
        samples = out_auto[0].get_pixmap(dpi=80, alpha=False).samples
        # Blue seal still visible after red-only auto detection.
        assert any(samples[i] > 120 for i in range(0, len(samples), 3))
    finally:
        out_auto.close()

    result = doc_mask.mask_document(
        data,
        "pdf",
        [],
        "blue-manual",
        seal_boxes=[{"page": 1, "bbox": [112, 52, 268, 208]}],
    )
    assert result["seals_removed"] == 1
    assert result["seal_residual"] == 0
    out = pymupdf.open(stream=result["content"], filetype="pdf")
    try:
        pix = out[0].get_pixmap(dpi=100, alpha=False, colorspace=pymupdf.csRGB)
        assert _red_pixels(out[0]) == 0
        # Entire manual rectangle is blank white, including the blue stamp.
        clip = pymupdf.Rect(112, 52, 268, 208)
        inside = out[0].get_pixmap(
            dpi=100, clip=clip, alpha=False, colorspace=pymupdf.csRGB
        )
        assert min(inside.samples) >= 245
        assert pix.width > 0
    finally:
        out.close()


def test_manual_seal_boxes_validation() -> None:
    data = _make_seal_pdf()
    with pytest.raises(ValueError, match="页码超出范围"):
        doc_mask.mask_document(
            data,
            "pdf",
            [],
            "bad-page",
            seal_boxes=[{"page": 2, "bbox": [10, 10, 40, 40]}],
        )
    with pytest.raises(ValueError, match="x1>x0"):
        doc_mask.mask_document(
            data,
            "pdf",
            [],
            "bad-box",
            seal_boxes=[{"page": 1, "bbox": [40, 40, 10, 10]}],
        )
    with pytest.raises(ValueError, match="格式不正确"):
        doc_mask.mask_document(
            data,
            "pdf",
            [],
            "bad-shape",
            seal_boxes=["not-a-box"],  # type: ignore[list-item]
        )


def test_restore_keeps_seal_cleared_while_restoring_fields() -> None:
    from mgiaudit.doc_mask import restore_document

    data = _make_seal_pdf(as_image=False)
    result = doc_mask.mask_document(
        data,
        "pdf",
        [{"value": "供方", "kind": "token"}],
        "seal-with-field",
        redact_seals=True,
    )
    assert result["seals_removed"] >= 1
    assert result["total"] >= 1
    mapping = {tok: info["original"] for tok, info in result["tokens"].items()}
    restored = restore_document(result["content"], "pdf", mapping)
    out = pymupdf.open(stream=restored["content"], filetype="pdf")
    try:
        assert "供方" in out[0].get_text("text")
        assert "合同专用章" not in out[0].get_text("text")
        assert _red_pixels(out[0]) == 0
    finally:
        out.close()
