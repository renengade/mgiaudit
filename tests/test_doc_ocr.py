"""Integration tests for scanned-PDF OCR (RapidOCR PP-OCRv6 worker)."""

from __future__ import annotations

import unittest

import pymupdf

from datamask import doc_mask, doc_ocr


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


if __name__ == "__main__":
    unittest.main()
