"""Tests for Word (.docx) / PDF field-level masking and restore."""

from __future__ import annotations

import io
import unittest

import pymupdf
from docx import Document

from mgiaudit import doc_mask


def _make_docx() -> bytes:
    doc = Document()
    doc.add_paragraph("A公司与张三签订合作协议，联系电话 13800138000。")
    table = doc.add_table(rows=1, cols=2)
    table.cell(0, 0).paragraphs[0].add_run("联系人：张三")
    table.cell(0, 1).paragraphs[0].add_run("A公司 财务部")
    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


def _make_cross_run_docx() -> bytes:
    doc = Document()
    paragraph = doc.add_paragraph()
    paragraph.add_run("合同甲方：")
    paragraph.add_run("A")
    paragraph.add_run("公司，金额100元。")
    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


def _make_pdf() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    try:
        page.insert_text(
            (72, 72),
            "ACorp 与张三签订合同 13800138000",
            fontname="china-s",
            fontsize=12,
        )
    except Exception:  # pragma: no cover - CJK 内置字体缺失时退回 ASCII
        page = doc.new_page()
        page.insert_text(
            (72, 72), "ACorp signed 13800138000", fontname="helv", fontsize=12
        )
    data = doc.tobytes()
    doc.close()
    return data


def _docx_text(data: bytes) -> str:
    doc = Document(io.BytesIO(data))
    parts = [p.text for p in doc.paragraphs]
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                parts.extend(p.text for p in cell.paragraphs)
    return "\n".join(parts)


class DocMaskTests(unittest.TestCase):
    def test_docx_inspect_candidates_and_segments(self) -> None:
        info = doc_mask.inspect_document(_make_docx(), "word")
        self.assertEqual(info["file_type"], "docx")
        self.assertGreaterEqual(info["segment_count"], 3)
        values = [item["value"] for item in info["candidates"]]
        self.assertIn("13800138000", values)

    def test_docx_mask_with_tokens_and_restore(self) -> None:
        data = _make_docx()
        fields = [
            {"value": "A公司", "kind": "token"},
            {"value": "张三", "kind": "token"},
            {"value": "13800138000", "kind": "token"},
        ]
        result = doc_mask.mask_document(data, "word", fields, "salt-doc")
        # A公司 ×2、张三 ×2、手机号 ×1
        self.assertEqual(result["total"], 5)
        self.assertEqual(len(result["tokens"]), 3)
        masked = _docx_text(result["content"])
        self.assertNotIn("A公司", masked)
        self.assertNotIn("张三", masked)
        self.assertNotIn("13800138000", masked)
        self.assertIn("⟦T:", masked)

        mapping = {t: v["original"] for t, v in result["tokens"].items()}
        restored = doc_mask.restore_document(result["content"], "word", mapping)
        self.assertEqual(restored["unresolved"], 0)
        text = _docx_text(restored["content"])
        self.assertIn("A公司与张三签订合作协议，联系电话 13800138000。", text)
        self.assertIn("联系人：张三", text)
        self.assertNotIn("⟦T:", text)

    def test_docx_mask_kind_replaces_with_blocks_and_no_tokens(self) -> None:
        result = doc_mask.mask_document(
            _make_docx(),
            "word",
            [{"value": "A公司", "kind": "mask"}],
            "salt-mask",
        )
        masked = _docx_text(result["content"])
        self.assertNotIn("A公司", masked)
        self.assertIn("▇▇▇", masked)
        self.assertEqual(result["tokens"], {})
        self.assertEqual(result["total"], 2)

    def test_docx_cross_run_field_is_replaced(self) -> None:
        data = _make_cross_run_docx()
        result = doc_mask.mask_document(
            data, "word", [{"value": "A公司", "kind": "token"}], "salt-cross"
        )
        self.assertEqual(result["total"], 1)
        text = _docx_text(result["content"])
        self.assertNotIn("A公司", text)
        self.assertIn("⟦T:", text)
        token = next(iter(result["tokens"]))
        restored = doc_mask.restore_document(
            result["content"], "word", {token: "A公司"}
        )
        self.assertIn("合同甲方：A公司，金额100元。", _docx_text(restored["content"]))

    def test_pdf_mask_with_tokens_and_restore(self) -> None:
        data = _make_pdf()
        info = doc_mask.inspect_document(data, "pdf")
        self.assertEqual(info["file_type"], "pdf")
        fields = [
            {"value": "ACorp", "kind": "token"},
            {"value": "13800138000", "kind": "token"},
        ]
        result = doc_mask.mask_document(data, "pdf", fields, "salt-pdf")
        self.assertEqual(result["total"], 2)
        self.assertEqual(len(result["tokens"]), 2)

        check = pymupdf.open(stream=result["content"], filetype="pdf")
        text = check[0].get_text()
        check.close()
        self.assertNotIn("ACorp", text)
        self.assertNotIn("13800138000", text)
        self.assertIn("[T:", text)
        self.assertEqual(
            doc_mask.scan_tokens(result["content"], "pdf"), set(result["tokens"])
        )

        mapping = {t: v["original"] for t, v in result["tokens"].items()}
        restored = doc_mask.restore_document(result["content"], "pdf", mapping)
        self.assertEqual(restored["unresolved"], 0)
        check = pymupdf.open(stream=restored["content"], filetype="pdf")
        text = check[0].get_text()
        check.close()
        self.assertIn("ACorp", text)
        self.assertIn("13800138000", text)
        self.assertNotIn("[T:", text)

    def test_pdf_mask_kind_blanks_original_text(self) -> None:
        result = doc_mask.mask_document(
            _make_pdf(), "pdf", [{"value": "ACorp", "kind": "mask"}], "salt-pm"
        )
        check = pymupdf.open(stream=result["content"], filetype="pdf")
        text = check[0].get_text()
        check.close()
        self.assertNotIn("ACorp", text)
        self.assertEqual(result["tokens"], {})

    def test_dispatch_rejects_unknown_type(self) -> None:
        with self.assertRaises(RuntimeError):
            doc_mask.inspect_document(b"x", "excel")
        with self.assertRaises(RuntimeError):
            doc_mask.mask_document(b"x", "excel", [], "s")


def test_docx_hyperlink_and_textbox_masking():
    from docx.oxml import OxmlElement

    doc = Document()
    paragraph = doc.add_paragraph("联系人：")
    run = OxmlElement("w:r")
    text = OxmlElement("w:t")
    text.text = "A公司"
    run.append(text)
    link = OxmlElement("w:hyperlink")
    link.append(run)
    paragraph._p.append(link)
    paragraph.add_run("，电话 13800138000")
    buffer = io.BytesIO()
    doc.save(buffer)
    data = buffer.getvalue()
    info = doc_mask.inspect_document(data, "word")
    assert "A公司" in info["text"]
    result = doc_mask.mask_document(
        data,
        "word",
        [
            {"value": "A公司", "kind": "token"},
            {"value": "13800138000", "kind": "token"},
        ],
        "salt-hyperlink",
    )
    assert {s["value"]: s["replacements"] for s in result["stats"]} == {
        "A公司": 1,
        "13800138000": 1,
    }
    masked = Document(io.BytesIO(result["content"]))
    assert "A公司" not in masked.element.body.xml
    assert "13800138000" not in masked.element.body.xml
    mapping = {t: v["original"] for t, v in result["tokens"].items()}
    restored = doc_mask.restore_document(result["content"], "word", mapping)
    assert restored["unresolved"] == 0 and restored["replaced"] == 2
    out = Document(io.BytesIO(restored["content"]))
    text_out = out.element.body.xml
    assert "A公司" in text_out and "13800138000" in text_out


def test_ocr_span_uses_character_widths_not_index_fraction():
    text = "6.2 云计算安全扩展要求"
    span = doc_mask._ocr_span_x(0.0, 100.0, text, 4, 9)
    assert span is not None
    start, end = span
    # old equal-width estimate gave 30.8..69.2 (shifted one CJK char too far
    # right); weighted estimate starts right after the narrower ASCII "6.2 ".
    assert 16.5 < start < 18.5
    assert 62.0 < end < 64.5


if __name__ == "__main__":
    unittest.main()
