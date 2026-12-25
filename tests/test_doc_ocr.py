"""Integration tests for scanned-PDF OCR (RapidOCR PP-OCRv6 worker)."""

from __future__ import annotations

import unittest

import pymupdf

from mgiaudit import doc_mask, doc_ocr, gui_service


def _scanned_pdf() -> bytes:
    src = pymupdf.open()
    page = src.new_page(width=595, height=842)
    page.insert_text(
        (60, 100), "武汉华大智造科技有限公司", fontname="china-s", fontsize=18
    )
    page.insert_text((60, 140), "联系人：张三", fontname="china-s", fontsize=14)
    pix = page.get_pixmap(dpi=150)
    out = pymupdf.open()
    scan_page = out.new_page(width=595, height=842)
    scan_page.insert_image(scan_page.rect, stream=pix.tobytes("png"))
    data = out.tobytes()
    out.close()
    src.close()
    return data


def _text_pdf() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((60, 100), "ACorp 13800138000", fontname="helv", fontsize=14)
    data = doc.tobytes()
    doc.close()
    return data


def _mixed_pdf() -> bytes:
    """Page 1 has a real text layer; page 2 is an image-only scan."""
    text_doc = pymupdf.open(stream=_text_pdf(), filetype="pdf")
    scan_doc = pymupdf.open(stream=_scanned_pdf(), filetype="pdf")
    out = pymupdf.open()
    out.insert_pdf(text_doc)
    out.insert_pdf(scan_doc)
    data = out.tobytes()
    out.close()
    scan_doc.close()
    text_doc.close()
    return data


def _region_darkness(data: bytes, bbox: list[float]) -> float:
    doc = pymupdf.open(stream=data, filetype="pdf")
    try:
        page = doc[0]
        pix = page.get_pixmap(dpi=150)
        sx = pix.width / page.rect.width
        sy = pix.height / page.rect.height
        x0, y0, x1, y1 = (
            int(bbox[0] * sx),
            int(bbox[1] * sy),
            int(bbox[2] * sx),
            int(bbox[3] * sy),
        )
        total = 0.0
        count = 0
        for y in range(max(0, y0), min(pix.height, y1), 2):
            for x in range(max(0, x0), min(pix.width, x1), 2):
                pixel = pix.pixel(x, y)
                total += sum(pixel[:3]) / 3
                count += 1
        return total / max(1, count)
    finally:
        doc.close()


@unittest.skipUnless(doc_ocr.ocr_available(), "OCR worker (.ocr-venv) not installed")
class ScannedPdfOcrTests(unittest.TestCase):
    def test_ppocrv6_recognizes_scanned_pdf(self) -> None:
        data = _scanned_pdf()
        self.assertFalse(doc_ocr.pdf_has_text(data))
        result = doc_ocr.ocr_pdf_cached(data)
        self.assertIn("PP-OCRv6", result["engine"])
        lines = result["pages"][0]["lines"]
        text = "\n".join(line["text"] for line in lines)
        self.assertIn("武汉华大智造科技有限公司", text)
        self.assertIn("张三", text)
        self.assertTrue(all(line["bbox"][2] > line["bbox"][0] for line in lines))
        # Cached result is reused by the masking step.
        self.assertIs(doc_ocr.ocr_pdf_cached(data), result)

    def test_mixed_pdf_ocrs_only_image_page(self) -> None:
        data = _mixed_pdf()
        self.assertEqual(doc_ocr.pdf_pages_without_text(data), [2])
        result = doc_ocr.ocr_pdf_cached(data)
        self.assertEqual([page["page"] for page in result["pages"]], [2])
        lines = result["pages"][0]["lines"]
        text = "\n".join(line["text"] for line in lines)
        self.assertIn("武汉华大智造科技有限公司", text)
        self.assertIn("张三", text)

    def test_scanned_pdf_mask_erases_image_and_restores(self) -> None:
        data = _scanned_pdf()
        ocr_result = doc_ocr.ocr_pdf_cached(data)
        line = ocr_result["pages"][0]["lines"][0]
        before = _region_darkness(data, line["bbox"])
        result = doc_mask.mask_document(
            data,
            "pdf",
            [
                {"value": "武汉华大智造科技有限公司", "kind": "token"},
                {"value": "张三", "kind": "token"},
            ],
            "salt-ocr",
            ocr_result=ocr_result,
        )
        self.assertEqual(result["total"], 2)
        self.assertEqual(len(result["tokens"]), 2)
        after = _region_darkness(result["content"], line["bbox"])
        self.assertGreater(after, before + 30)
        masked_text = "".join(
            page.get_text("text")
            for page in pymupdf.open(stream=result["content"], filetype="pdf")
        )
        self.assertNotIn("武汉华大智造科技有限公司", masked_text)
        self.assertIn("[T:", masked_text)

        mapping = {token: info["original"] for token, info in result["tokens"].items()}
        restored = doc_mask.restore_document(result["content"], "pdf", mapping)
        self.assertEqual(restored["unresolved"], 0)
        self.assertEqual(restored["replaced"], 2)
        out = pymupdf.open(stream=restored["content"], filetype="pdf")
        try:
            text = out[0].get_text()
        finally:
            out.close()
        self.assertIn("武汉华大智造科技有限公司", text)
        self.assertIn("张三", text)


def test_pdf_pages_without_text_is_per_page() -> None:
    assert doc_ocr.pdf_pages_without_text(_text_pdf()) == []
    assert doc_ocr.pdf_pages_without_text(_scanned_pdf()) == [1]
    assert doc_ocr.pdf_pages_without_text(_mixed_pdf()) == [2]
    assert doc_ocr.pdf_needs_ocr(_mixed_pdf()) is True
    assert doc_ocr.pdf_needs_ocr(_text_pdf()) is False


def test_garbled_text_layer_detection_and_masking() -> None:
    garbage = (
        "!\"#$%&'()*+,-./0123456789:;<=>?@ABCDEFGHIJKLMNOPQRSTUVWXYZ"
        "[\\]^_`abcdefghijklmnopqrstuvwxyz{|}~" * 2
    )
    assert doc_ocr.page_text_is_garbled(garbage) is True
    assert doc_ocr.page_text_is_garbled("ACorp 13800138000") is False
    assert (
        doc_ocr.page_text_is_garbled(
            "GB/T 22239—2019 信息安全技术 网络安全等级保护基本要求"
        )
        is False
    )
    assert doc_ocr.page_text_is_garbled("short") is False

    data = _text_pdf()
    doc = pymupdf.open(stream=data, filetype="pdf")
    try:
        rect = doc[0].search_for("ACorp 13800138000")[0]
    finally:
        doc.close()
    ocr_result = {
        "engine": "mock",
        "pages": [
            {
                "page": 1,
                "lines": [
                    {
                        "text": "ACorp 13800138000",
                        "score": 0.95,
                        "bbox": [rect.x0, rect.y0, rect.x1, rect.y1],
                    }
                ],
            }
        ],
    }
    # Pretend the text layer is garbled: masking must use OCR line boxes
    # instead of search_for on the (unusable) text layer.
    original = doc_ocr.page_text_is_garbled
    doc_ocr.page_text_is_garbled = lambda _text: True
    try:
        result = doc_mask.mask_document(
            data,
            "pdf",
            [{"value": "ACorp", "kind": "token"}],
            "salt-garbled",
            ocr_result=ocr_result,
        )
    finally:
        doc_ocr.page_text_is_garbled = original
    assert result["total"] == 1
    check = pymupdf.open(stream=result["content"], filetype="pdf")
    try:
        text = check[0].get_text()
    finally:
        check.close()
    assert "ACorp" not in text
    assert "[T:" in text


def test_text_only_pdf_skips_render_and_ocr(monkeypatch) -> None:
    data = _text_pdf()

    def fail(*_args, **_kwargs):
        raise AssertionError("text-only PDF must not render or OCR")

    monkeypatch.setattr(doc_ocr, "_render_pdf_pages", fail)
    monkeypatch.setattr(doc_ocr, "_run_worker", fail)
    doc_ocr.clear_cache()
    assert doc_ocr.ocr_pdf_cached(data)["pages"] == []

    info = gui_service.inspect_document(data, "text.pdf")
    assert info["segment_count"] == 1
    assert "ACorp" in info["text"]
    assert not info.get("ocr_error")
    assert not info.get("ocr_applied")


def test_ocr_pdf_renders_only_image_pages(monkeypatch, tmp_path) -> None:
    data = _mixed_pdf()
    rendered: list[list[int]] = []

    def fake_render(pdf: bytes, pages: list[int]):
        rendered.append(list(pages))
        png = tmp_path / "page_2.png"
        png.write_bytes(b"png")
        return (
            [{"page": 2, "path": str(png)}],
            [
                {
                    "page": 2,
                    "pixel_width": 100,
                    "pixel_height": 200,
                    "point_width": 50,
                    "point_height": 100,
                }
            ],
        )

    def fake_worker(images):
        assert [item["page"] for item in images] == [2]
        return {
            "engine": "mock",
            "pages": {
                "2": {
                    "lines": [
                        {
                            "text": "张三",
                            "score": 0.9,
                            "box": [[10, 20], [30, 20], [30, 40], [10, 40]],
                        }
                    ]
                }
            },
        }

    monkeypatch.setattr(doc_ocr, "ocr_available", lambda: True)
    monkeypatch.setattr(doc_ocr, "_render_pdf_pages", fake_render)
    monkeypatch.setattr(doc_ocr, "_run_worker", fake_worker)
    doc_ocr.clear_cache()
    result = doc_ocr.ocr_pdf_cached(data)
    assert rendered == [[2]]
    assert [page["page"] for page in result["pages"]] == [2]
    assert result["pages"][0]["lines"][0]["bbox"] == [5.0, 10.0, 15.0, 20.0]


def test_mixed_document_inspect_merges_text_and_ocr(monkeypatch) -> None:
    data = _mixed_pdf()
    fake = {
        "engine": "mock",
        "pages": [
            {
                "page": 2,
                "lines": [
                    {
                        "text": "联系人：张三",
                        "score": 0.9,
                        "bbox": [50.0, 80.0, 200.0, 110.0],
                    }
                ],
            }
        ],
    }
    calls = []

    def fake_ocr(pdf: bytes):
        calls.append(pdf)
        return fake

    monkeypatch.setattr(doc_ocr, "ocr_available", lambda: True)
    monkeypatch.setattr(doc_ocr, "ocr_pdf_cached", fake_ocr)
    info = gui_service.inspect_document(data, "mixed.pdf")
    assert calls == [data]
    assert "_page_texts" not in info
    assert info["ocr_applied"] is True
    assert info["ocr_pages"] == 1
    assert [seg["label"] for seg in info["segments"]] == [
        "第 1 页",
        "第 2 页（OCR）",
    ]
    assert "ACorp" in info["segments"][0]["text"]
    assert "张三" in info["segments"][1]["text"]
    assert "ACorp" in info["text"] and "张三" in info["text"]
    assert not info.get("ocr_error")


def test_mixed_pdf_mask_uses_text_page_and_ocr_page() -> None:
    data = _mixed_pdf()
    ocr_result = {
        "engine": "mock",
        "pages": [
            {
                "page": 2,
                "lines": [
                    {
                        "text": "联系人：张三",
                        "score": 0.9,
                        "bbox": [50.0, 80.0, 200.0, 110.0],
                    }
                ],
            }
        ],
    }
    result = doc_mask.mask_document(
        data,
        "pdf",
        [
            {"value": "ACorp", "kind": "token"},
            {"value": "张三", "kind": "token"},
        ],
        "salt-mixed",
        ocr_result=ocr_result,
    )
    assert result["total"] == 2
    assert {item["value"]: item["replacements"] for item in result["stats"]} == {
        "ACorp": 1,
        "张三": 1,
    }
    check = pymupdf.open(stream=result["content"], filetype="pdf")
    try:
        page1 = check[0].get_text()
        page2 = check[1].get_text()
    finally:
        check.close()
    assert "ACorp" not in page1 and "[T:" in page1
    assert "张三" not in page2 and "[T:" in page2


if __name__ == "__main__":
    unittest.main()
