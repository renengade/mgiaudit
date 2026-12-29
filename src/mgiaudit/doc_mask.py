"""Word (.docx) / 文本层 PDF (.pdf) 的字段级脱敏与还原。

处理方式（与 Excel 表格脱敏共享 vault / Token 机制）：

* 用户指定要脱敏的字段（例如 “A公司”），并选择处理方式：
  - ``token`` —— 一致性 Token 替换所有出现位置。Word 使用 ``⟦T:…⟧``，
    PDF 使用纯 ASCII 形式 ``[T:…]``（便于在 PDF 内置字体中渲染），
    映射写入加密 vault，可离线还原；
  - ``mask`` —— 用等长的 ``▇`` 覆盖原文（不可还原，不写 vault）。
* 另外自动识别手机号 / 证件号 / 邮箱等常见 PII，作为候选字段供勾选。

实现要点：

* Word 直接在原 .docx 副本上按 run 改写（跨 run 的字段先合并定位、
  再分段写回），尽量保留原有样式；覆盖正文、表格（含嵌套）、页眉页脚。
* PDF 使用 PyMuPDF 的真实 redaction：先永久删除原文文本，再在原位置
  写回 Token，而不是叠加黑色矩形。
"""

from __future__ import annotations

import hashlib
import hmac
import io
import math
import re
from typing import Any

import numpy as np

MASK_CHAR = "▇"

# Word / Excel 中使用的 Token 形式（与 masker.TOKEN_RE 保持一致）。
DOC_TOKEN_RE = re.compile(r"⟦T:[0-9a-f]{8,32}⟧")
# PDF 内使用的 ASCII Token 形式，避免内置 base14 字体缺少 ⟦⟧ 字形。
PDF_TOKEN_RE = re.compile(r"\[T:[0-9a-f]{8,32}\]")

FIELD_KINDS = ("token", "mask")

# 自动识别候选所用的 PII 名称（取自 masker.PII_PATTERNS 的子集，避免误报）。
AUTO_PATTERN_NAMES = ("email", "phone", "cn_id", "passport", "vehicle_plate", "wxid")


# ---------------------------------------------------------------------------
# Tokens
# ---------------------------------------------------------------------------


def make_doc_token(original: str, salt: str) -> str:
    """Word 侧一致性 Token：HMAC-SHA256(salt, ``generic|original``) 前 12 位。"""
    digest = hmac.new(
        salt.encode("utf-8"), ("generic|" + original).encode("utf-8"), hashlib.sha256
    ).hexdigest()[:12]
    return f"⟦T:{digest}⟧"


def make_pdf_token(original: str, salt: str) -> str:
    """PDF 侧 ASCII Token，便于在 redaction 替换文本中渲染。"""
    digest = hmac.new(
        salt.encode("utf-8"), ("generic|" + original).encode("utf-8"), hashlib.sha256
    ).hexdigest()[:12]
    return f"[T:{digest}]"


def _auto_candidates(text: str, limit: int = 30) -> list[dict[str, Any]]:
    """Scan free text for common PII values as candidate fields."""
    if not text:
        return []
    from collections import Counter

    from mgiaudit.masker import PII_PATTERNS

    counter: Counter[str] = Counter()
    for name, pattern in PII_PATTERNS:
        if name not in AUTO_PATTERN_NAMES:
            continue
        for match in pattern.finditer(text):
            counter[match.group(0)] += 1
    items = sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))
    return [{"value": value, "count": count} for value, count in items[:limit]]


# ---------------------------------------------------------------------------
# Word (.docx)
# ---------------------------------------------------------------------------


def _open_docx(data: bytes) -> Any:
    try:
        from docx import Document
    except ImportError as exc:  # pragma: no cover - guarded by project deps
        raise RuntimeError(
            "Word 支持需要 python-docx：请运行 uv sync 安装依赖。"
        ) from exc
    try:
        return Document(io.BytesIO(data))
    except Exception as exc:
        raise RuntimeError(f"无法读取该 Word 文档：{exc}") from exc


def _docx_paragraphs(doc: Any) -> list[tuple[str, Any]]:
    """All text-bearing paragraphs: body, tables (nested), headers/footers."""
    entries: list[tuple[str, Any]] = []

    def walk_paragraphs(paragraphs: Any, where: str) -> None:
        for idx, paragraph in enumerate(paragraphs, 1):
            if paragraph.text and paragraph.text.strip():
                entries.append((f"{where}第{idx}段", paragraph))

    def walk_tables(tables: Any, where: str) -> None:
        for t_idx, table in enumerate(tables, 1):
            for r_idx, row in enumerate(table.rows, 1):
                for c_idx, cell in enumerate(row.cells, 1):
                    prefix = f"{where}表格{t_idx}({r_idx},{c_idx})"
                    walk_paragraphs(cell.paragraphs, prefix + " ")
                    walk_tables(cell.tables, prefix + " ")

    walk_paragraphs(doc.paragraphs, "正文")
    walk_tables(doc.tables, "正文")
    for s_idx, section in enumerate(doc.sections, 1):
        parts = (
            ("页眉", getattr(section, "header", None)),
            ("页脚", getattr(section, "footer", None)),
            ("首页页眉", getattr(section, "first_page_header", None)),
            ("首页页脚", getattr(section, "first_page_footer", None)),
            ("偶数页页眉", getattr(section, "even_page_header", None)),
            ("偶数页页脚", getattr(section, "even_page_footer", None)),
        )
        for part_name, part in parts:
            if part is None:
                continue
            try:
                walk_paragraphs(part.paragraphs, f"节{s_idx}{part_name}")
                walk_tables(part.tables, f"节{s_idx}{part_name}")
            except Exception:  # noqa: BLE001 - 部分节可能没有对应部件
                continue
    return entries


def _docx_xml_parts(doc: Any) -> list[Any]:
    """Word XML parts that can contain user-visible paragraphs."""
    pattern = re.compile(
        r"^/word/(document|header\d*|footer\d*|footnotes|endnotes|comments)\.xml$"
    )
    parts: list[Any] = []
    try:
        candidates = list(doc.part.package.parts)
    except Exception:  # noqa: BLE001
        return parts
    for part in candidates:
        element = getattr(part, "element", None)
        if element is None:
            continue
        if pattern.match(str(getattr(part, "partname", ""))):
            parts.append(element)
    return parts


def _paragraph_text_nodes(paragraph_el: Any, qn: Any) -> list[Any]:
    """``w:t`` nodes owned by this paragraph (excluding nested text boxes)."""
    nodes: list[Any] = []
    for node in paragraph_el.iter(qn("w:t")):
        ancestor = node.getparent()
        while ancestor is not None and ancestor.tag != qn("w:p"):
            ancestor = ancestor.getparent()
        if ancestor is paragraph_el:
            nodes.append(node)
    return nodes


def _replace_in_xml_paragraph(
    paragraph_el: Any, qn: Any, find_spans: Any, on_replace: Any = None
) -> int:
    nodes = _paragraph_text_nodes(paragraph_el, qn)
    if not nodes:
        return 0
    texts = [node.text or "" for node in nodes]
    if not any(texts):
        return 0
    starts: list[int] = []
    position = 0
    for text in texts:
        starts.append(position)
        position += len(text)
    spans = find_spans("".join(texts))
    if not spans:
        return 0
    for start, end, replacement, value in reversed(spans):
        done = False
        for idx, _node in enumerate(nodes):
            node_start = starts[idx]
            node_end = node_start + len(texts[idx])
            if node_end <= start or node_start >= end:
                continue
            if not done:
                local_start = start - node_start
                local_end = min(end - node_start, len(texts[idx]))
                texts[idx] = (
                    texts[idx][:local_start] + replacement + texts[idx][local_end:]
                )
                done = True
            else:
                local_end = min(end - node_start, len(texts[idx]))
                texts[idx] = texts[idx][local_end:]
        if on_replace is not None:
            on_replace(value)
    xml_space = "{http://www.w3.org/XML/1998/namespace}space"
    for node, text in zip(nodes, texts):
        node.text = text
        if text[:1].isspace() or text[-1:].isspace():
            node.set(xml_space, "preserve")
    return len(spans)


def _replace_in_docx(doc: Any, find_spans: Any, on_replace: Any = None) -> int:
    """Apply span replacement across all Word XML parts (body, tables,
    headers/footers, text boxes, hyperlinks, footnotes, endnotes, comments)."""
    from docx.oxml.ns import qn

    total = 0
    for root in _docx_xml_parts(doc):
        for paragraph_el in root.iter(qn("w:p")):
            total += _replace_in_xml_paragraph(paragraph_el, qn, find_spans, on_replace)
    return total


def _docx_xml_text(doc: Any) -> str:
    from docx.oxml.ns import qn

    lines: list[str] = []
    for root in _docx_xml_parts(doc):
        for paragraph_el in root.iter(qn("w:p")):
            text = "".join(
                node.text or "" for node in _paragraph_text_nodes(paragraph_el, qn)
            )
            if text.strip():
                lines.append(text)
    return "\n".join(lines)


def inspect_docx(data: bytes) -> dict[str, Any]:
    doc = _open_docx(data)
    entries = _docx_paragraphs(doc)
    segments = [
        {"kind": "text", "label": label, "text": paragraph.text.strip()}
        for label, paragraph in entries[:400]
    ]
    full_text = _docx_xml_text(doc) or "\n".join(
        paragraph.text for _label, paragraph in entries
    )
    return {
        "file_type": "docx",
        "segments": segments,
        "segment_count": len(entries),
        "text": full_text,
        "candidates": _auto_candidates(full_text),
    }


def _ordered_fields(fields: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        (f for f in fields if str(f.get("value", "")).strip()),
        key=lambda f: len(str(f["value"])),
        reverse=True,
    )


def mask_docx(data: bytes, fields: list[dict[str, Any]], salt: str) -> dict[str, Any]:
    doc = _open_docx(data)
    tokens: dict[str, dict[str, str]] = {}
    counters: dict[str, int] = {str(f["value"]): 0 for f in fields}
    cache: dict[tuple[str, str], str] = {}

    def replacement(value: str, kind: str) -> str:
        key = (value, kind)
        if key not in cache:
            if kind == "mask":
                cache[key] = MASK_CHAR * len(value)
            else:
                token = make_doc_token(value, salt)
                tokens[token] = {"original": value, "type": "generic", "field": "doc"}
                cache[key] = token
        return cache[key]

    ordered = _ordered_fields(fields)

    def find_spans(text: str) -> list[tuple[int, int, str, str]]:
        return [
            (start, end, replacement(value, kind), value)
            for start, end, value, kind in _field_matches(text, ordered)
        ]

    def on_replace(value: str) -> None:
        counters[value] = counters.get(value, 0) + 1

    _replace_in_docx(doc, find_spans, on_replace)

    buffer = io.BytesIO()
    doc.save(buffer)
    stats = [
        {
            "value": str(f["value"]),
            "kind": str(f.get("kind", "token")),
            "replacements": counters.get(str(f["value"]), 0),
        }
        for f in fields
    ]
    return {
        "content": buffer.getvalue(),
        "tokens": tokens,
        "stats": stats,
        "total": sum(item["replacements"] for item in stats),
    }


def restore_docx(data: bytes, mapping: dict[str, str]) -> dict[str, Any]:
    doc = _open_docx(data)
    items = sorted(mapping.items(), key=lambda kv: len(kv[0]), reverse=True)

    def find_spans(text: str) -> list[tuple[int, int, str, str]]:
        spans: list[tuple[int, int, str, str]] = []
        for token, original in items:
            token = str(token)
            start = 0
            while True:
                idx = text.find(token, start)
                if idx < 0:
                    break
                spans.append((idx, idx + len(token), str(original), token))
                start = idx + len(token)
        spans.sort(key=lambda s: s[0])
        result: list[tuple[int, int, str, str]] = []
        last_end = -1
        for span in spans:
            if span[0] >= last_end:
                result.append(span)
                last_end = span[1]
        return result

    replaced = _replace_in_docx(doc, find_spans)

    buffer = io.BytesIO()
    doc.save(buffer)
    full_text = _docx_xml_text(doc)
    unresolved = sum(
        1 for match in DOC_TOKEN_RE.finditer(full_text) if match.group(0) not in mapping
    )
    return {
        "content": buffer.getvalue(),
        "replaced": replaced,
        "unresolved": unresolved,
    }


# ---------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------


def _open_pdf(data: bytes) -> Any:
    try:
        import pymupdf
    except ImportError as exc:  # pragma: no cover - guarded by project deps
        raise RuntimeError("PDF 支持需要 PyMuPDF：请运行 uv sync 安装依赖。") from exc
    try:
        return pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:
        raise RuntimeError(f"无法读取该 PDF 文件：{exc}") from exc


def _pdf_rect(values: tuple[float, float, float, float]) -> Any:
    import pymupdf

    return pymupdf.Rect(values)


class _RectGrid:
    """Spatial hash for redaction rectangles (avoids O(n²) overlap scans)."""

    def __init__(self, cell: float = 32.0) -> None:
        self.cell = cell
        self._cells: dict[tuple[int, int], list[Any]] = {}

    def _keys(self, rect: Any) -> Any:
        size = self.cell
        for gx in range(int(rect.x0 // size), int(rect.x1 // size) + 1):
            for gy in range(int(rect.y0 // size), int(rect.y1 // size) + 1):
                yield (gx, gy)

    def intersects(self, rect: Any) -> bool:
        for key in self._keys(rect):
            for other in self._cells.get(key, ()):
                if rect.intersects(other):
                    return True
        return False

    def add(self, rect: Any) -> None:
        for key in self._keys(rect):
            self._cells.setdefault(key, []).append(rect)


def _normalize_pdf_text(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


# ---------------------------------------------------------------------------
# PDF seal detection / redaction
# ---------------------------------------------------------------------------

_AUTO_SEAL_DPI = 120
_SEAL_BLOCK = 2
_SEAL_KEYWORDS = ("盖章", "签章", "印章", "合同专用章", "公章", "专用章")


def _render_color_masks(
    page: Any, dpi: int
) -> tuple[np.ndarray, np.ndarray] | None:
    """Return ``(ink_mask, red_mask)`` for the rendered PDF page.

    ``dark`` catches black/gray/scanned seals; ``red``/``blue`` catch colored
    ink whose brightest channel may exceed the dark threshold.
    """
    try:
        import pymupdf

        pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, alpha=False)
        arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(
            pix.height, pix.width, pix.n
        )
    except Exception:  # noqa: BLE001 - detection must not break masking
        return None
    r = arr[..., 0].astype(np.int16)
    g = arr[..., 1].astype(np.int16)
    b = arr[..., 2].astype(np.int16)
    red = (r >= 80) & (r - g >= 18) & (r - b >= 10)
    blue = (b >= 80) & (b - r >= 18) & (b - g >= 10)
    dark = np.maximum(np.maximum(r, g), b) < 215
    return red | blue | dark, red


def _render_red_mask(page: Any, dpi: int) -> np.ndarray | None:
    masks = _render_color_masks(page, dpi)
    return None if masks is None else masks[1]


def _render_ink_mask(page: Any, dpi: int) -> np.ndarray | None:
    masks = _render_color_masks(page, dpi)
    return None if masks is None else masks[0]


def _page_may_contain_seal(page: Any, raw_text: str) -> bool:
    if any(keyword in (raw_text or "") for keyword in _SEAL_KEYWORDS):
        return True
    try:
        if page.get_images(full=True):
            return True
        if page.first_annot is not None:
            return True
        if page.get_drawings():
            return True
    except Exception:  # noqa: BLE001
        return True
    return False


def _page_may_contain_red_seal(page: Any, raw_text: str) -> bool:
    return _page_may_contain_seal(page, raw_text)


def _edge_red_strips(red: np.ndarray, page_rect: Any) -> list[Any]:
    """Clear thin red bleed/slivers touching the page border."""
    import pymupdf

    height, width = red.shape
    zoom = _AUTO_SEAL_DPI / 72.0
    band = max(4, int(round(12.0 * zoom)))
    gap = max(2, int(round(12.0 * zoom)))
    max_len = int(round(260.0 * zoom))
    strips: list[Any] = []

    def add_runs(
        active_rows: np.ndarray, counts: np.ndarray, vertical: bool, side: int
    ) -> None:
        indices = np.flatnonzero(active_rows)
        if not len(indices):
            return
        start = prev = int(indices[0])
        run_count = int(counts[start])
        runs: list[tuple[int, int, int]] = []
        for idx in indices[1:]:
            pos = int(idx)
            if pos <= prev + gap:
                prev = pos
                run_count += int(counts[pos])
            else:
                runs.append((start, prev, run_count))
                start = prev = pos
                run_count = int(counts[pos])
        runs.append((start, prev, run_count))
        for first, last, count in runs:
            if count < 2 or last - first + 1 > max_len:
                continue
            lo = first / zoom
            hi = (last + 1) / zoom
            edge = band / zoom
            if vertical:
                x0, x1 = (
                    (0.0, edge)
                    if side == 0
                    else (page_rect.width - edge, page_rect.width)
                )
                rect = pymupdf.Rect(x0, lo, x1, hi)
            else:
                y0, y1 = (
                    (0.0, edge)
                    if side == 0
                    else (page_rect.height - edge, page_rect.height)
                )
                rect = pymupdf.Rect(lo, y0, hi, y1)
            rect = rect & page_rect
            if not rect.is_empty:
                strips.append(rect)

    if band * 2 < width:
        add_runs(red[:, :band].any(axis=1), red[:, :band].sum(axis=1), True, 0)
        add_runs(
            red[:, width - band :].any(axis=1),
            red[:, width - band :].sum(axis=1),
            True,
            1,
        )
    if band * 2 < height:
        add_runs(red[:band, :].any(axis=0), red[:band, :].sum(axis=0), False, 0)
        add_runs(
            red[height - band :, :].any(axis=0),
            red[height - band :, :].sum(axis=0),
            False,
            1,
        )
    return strips


def _seal_boxes_from_mask(
    mask: np.ndarray, zoom: float
) -> list[tuple[float, float, float, float]]:
    """Return seal rectangles in ``pixels / zoom`` coordinates.

    Seal outer rings form a large round component (even when inner text makes
    a smaller closed text ring, or page text/signatures overlap the seal).
    Dense text, tables and QR codes are rejected by aspect, density and ring
    coverage checks.

    shortcut: 仅识别圆形/椭圆环形印章；矩形章、实心章或无连续外环的严重残缺章需手动框选。
    """
    if mask is None or mask.size == 0 or not bool(mask.any()):
        return []
    height, width = mask.shape
    block = _SEAL_BLOCK
    gh, gw = height // block, width // block
    if gh <= 0 or gw <= 0:
        return []
    grid = mask[: gh * block, : gw * block].reshape(
        gh, block, gw, block
    ).any(axis=(1, 3))
    seen = np.zeros_like(grid, dtype=bool)
    components: list[tuple[int, int, int, int, int, list[tuple[int, int]]]] = []
    for y0, x0 in zip(*np.nonzero(grid)):
        y0, x0 = int(y0), int(x0)
        if seen[y0, x0]:
            continue
        seen[y0, x0] = True
        stack = [(y0, x0)]
        min_y = max_y = y0
        min_x = max_x = x0
        count = 0
        cells: list[tuple[int, int]] = []
        while stack:
            y, x = stack.pop()
            count += 1
            cells.append((y, x))
            min_y, max_y = min(min_y, y), max(max_y, y)
            min_x, max_x = min(min_x, x), max(max_x, x)
            for ny in range(max(0, y - 1), min(gh, y + 2)):
                for nx in range(max(0, x - 1), min(gw, x + 2)):
                    if grid[ny, nx] and not seen[ny, nx]:
                        seen[ny, nx] = True
                        stack.append((ny, nx))
        components.append((count, min_x, min_y, max_x, max_y, cells))
    components.sort(key=lambda item: -item[0])

    angles = np.linspace(0.0, 2.0 * math.pi, 144, endpoint=False)
    cos_a = np.cos(angles)
    sin_a = np.sin(angles)
    factors = (0.82, 0.86, 0.90, 0.94, 0.98, 1.02, 1.06, 1.10)
    boxes: list[tuple[float, float, float, float]] = []
    for count, min_x, min_y, max_x, max_y, cells in components:
        grid_w = max_x - min_x + 1
        grid_h = max_y - min_y + 1
        pdf_w = grid_w * block / zoom
        pdf_h = grid_h * block / zoom
        if min(pdf_w, pdf_h) < 30.0 or max(pdf_w, pdf_h) > 360.0:
            continue
        aspect = pdf_w / max(pdf_h, 0.001)
        if not 0.6 <= aspect <= 1.67:
            continue
        density = count / max(1, grid_w * grid_h)
        if density < 0.02 or density > 0.45:
            continue
        cx = (min_x + max_x) / 2.0
        cy = (min_y + max_y) / 2.0
        half_w, half_h = grid_w / 2.0, grid_h / 2.0
        cell_set = set(cells)
        hits = 0
        for cos_v, sin_v in zip(cos_a, sin_a):
            for factor in factors:
                gx = int(round(cx + cos_v * half_w * factor))
                gy = int(round(cy + sin_v * half_h * factor))
                if (gy, gx) in cell_set:
                    hits += 1
                    break
        if hits / len(angles) < 0.85:
            continue
        corner_w = max(1, int(round(grid_w * 0.15)))
        corner_h = max(1, int(round(grid_h * 0.15)))
        corner_ink = sum(
            1
            for gy, gx in cells
            if (gx - min_x < corner_w or gx - min_x >= grid_w - corner_w)
            and (gy - min_y < corner_h or gy - min_y >= grid_h - corner_h)
        )
        if corner_ink / max(count, 1) > 0.18:
            continue
        x0 = min_x * block / zoom
        y0 = min_y * block / zoom
        x1 = (max_x + 1) * block / zoom
        y1 = (max_y + 1) * block / zoom
        margin = max(3.0, min(6.0, 0.04 * min(pdf_w, pdf_h)))
        box = (
            x0 - margin,
            y0 - margin,
            x1 + margin,
            y1 + margin,
        )
        if any(
            box[0] < other[2]
            and box[2] > other[0]
            and box[1] < other[3]
            and box[3] > other[1]
            for other in boxes
        ):
            continue
        boxes.append(box)
    return boxes


def _detect_seals(page: Any) -> list[Any]:
    """Return PDF-point rectangles around red/black/blue/scanned seals on a page."""
    import pymupdf

    masks = _render_color_masks(page, _AUTO_SEAL_DPI)
    if masks is None:
        return []
    ink, red = masks
    zoom = _AUTO_SEAL_DPI / 72.0
    seals: list[Any] = []
    for x0, y0, x1, y1 in _seal_boxes_from_mask(ink, zoom):
        rect = pymupdf.Rect(x0, y0, x1, y1) & page.rect
        if not rect.is_empty:
            seals.append(rect)
    for strip in _edge_red_strips(red, page.rect):
        if not any(strip.intersects(existing) for existing in seals):
            seals.append(strip)
    seals.sort(key=lambda r: (round(r.y0, 1), round(r.x0, 1)))
    return seals


def _detect_red_seals(page: Any) -> list[Any]:
    return _detect_seals(page)


def _manual_seal_rects(seal_boxes: Any) -> dict[int, list[Any]]:
    """Validate manual ``[{page, bbox:[x0,y0,x1,y1]}]`` PDF-point boxes."""
    import pymupdf

    result: dict[int, list[Any]] = {}
    if seal_boxes is None:
        return result
    if not isinstance(seal_boxes, (list, tuple)):
        raise ValueError("手动印章区域必须是数组。")
    for index, item in enumerate(seal_boxes):
        if not isinstance(item, dict):
            raise ValueError(f"手动印章区域[{index}] 格式不正确。")
        try:
            page = int(item.get("page"))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"手动印章区域[{index}] 缺少有效页码。") from exc
        if page < 1:
            raise ValueError(f"手动印章区域[{index}] 页码必须从 1 开始。")
        bbox = item.get("bbox")
        if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
            raise ValueError(f"手动印章区域[{index}] bbox 必须是 4 个数字。")
        try:
            x0, y0, x1, y1 = (float(v) for v in bbox)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"手动印章区域[{index}] bbox 含无效数字。") from exc
        if not all(math.isfinite(v) for v in (x0, y0, x1, y1)):
            raise ValueError(f"手动印章区域[{index}] bbox 含非有限数字。")
        if x1 <= x0 or y1 <= y0:
            raise ValueError(f"手动印章区域[{index}] bbox 必须满足 x1>x0 且 y1>y0。")
        result.setdefault(page, []).append(pymupdf.Rect(x0, y0, x1, y1))
    return result


def _seal_mask_pixels(mask: np.ndarray | None, rects: list[Any]) -> int:
    if mask is None or mask.size == 0:
        return 0
    height, width = mask.shape
    total = 0
    for rect in rects:
        x0 = max(0, int(math.floor(rect.x0)))
        y0 = max(0, int(math.floor(rect.y0)))
        x1 = min(width, int(math.ceil(rect.x1)))
        y1 = min(height, int(math.ceil(rect.y1)))
        if x1 > x0 and y1 > y0:
            total += int(mask[y0:y1, x0:x1].sum())
    return total


def _seal_red_pixels(page: Any, rects: list[Any]) -> int:
    return _seal_mask_pixels(_render_red_mask(page, 72), rects)


def _seal_ink_pixels(page: Any, rects: list[Any]) -> int:
    return _seal_mask_pixels(_render_ink_mask(page, 72), rects)


def _pdf_fontsize(rect: Any, text_length: int) -> float:
    by_height = max(4.0, rect.height * 0.8)
    by_width = rect.width / max(1, text_length) / 0.62
    return round(min(by_height, by_width, 9.0), 1)


def _apply_redactions(
    page: Any, *, erase_images: bool = False, remove_graphics: bool = False
) -> None:
    images = 2 if erase_images else 0
    kwargs: dict[str, Any] = {"images": images}
    if remove_graphics:
        kwargs["graphics"] = 2
    try:
        page.apply_redactions(**kwargs)
    except TypeError:  # pragma: no cover - 旧版本参数名不同
        try:
            page.apply_redactions(images=images)
        except TypeError:
            page.apply_redactions()


def _draw_fitted_text(page: Any, rect: Any, text: str) -> None:
    """Draw ``text`` on the page over the redacted rectangle (never wraps).

    PyMuPDF's built-in redaction text insertion wraps or drops text when the
    replacement Token is wider than the original field; drawing separately
    keeps the Token on one line and searchable for restoration.
    """
    fontname = "china-s" if any(ord(ch) > 127 for ch in text) else "helv"
    size = _pdf_fontsize(rect, len(text))
    size = max(4.0, min(size, 11.0))
    char_width = size if fontname == "china-s" else size * 0.58
    width = len(text) * char_width
    x = float(rect.x0)
    page_width = float(page.rect.width)
    if x + width > page_width - 3:
        x = max(3.0, page_width - 3 - width)
    baseline = float(rect.y0) + max(
        size, min(float(rect.height) * 0.8, float(rect.height) - 1)
    )
    page.insert_text(
        (x, baseline),
        text,
        fontname=fontname,
        fontsize=size,
        color=(0, 0, 0),
    )


def inspect_pdf(
    data: bytes, include_page_texts: bool = False, include_seals: bool = False
) -> dict[str, Any]:
    doc = _open_pdf(data)
    segments: list[dict[str, Any]] = []
    texts: list[str] = []
    page_texts: list[tuple[int, str]] = []
    seals: list[dict[str, Any]] = []
    try:
        for page_idx, page in enumerate(doc, 1):
            text = page.get_text("text")
            texts.append(text)
            page_texts.append((page_idx, text))
            if include_seals and _page_may_contain_seal(page, text):
                for rect in _detect_seals(page):
                    seals.append(
                        {
                            "page": page_idx,
                            "bbox": [
                                round(float(rect.x0), 2),
                                round(float(rect.y0), 2),
                                round(float(rect.x1), 2),
                                round(float(rect.y1), 2),
                            ],
                        }
                    )
            cleaned = text.strip()
            if cleaned:
                segments.append(
                    {
                        "kind": "page",
                        "label": f"第 {page_idx} 页",
                        "text": cleaned[:600],
                    }
                )
    finally:
        doc.close()
    full_text = "\n".join(texts)
    info = {
        "file_type": "pdf",
        "segments": segments,
        "segment_count": len(segments),
        "text": full_text,
        "candidates": _auto_candidates(full_text),
    }
    if include_seals:
        info["seals"] = seals
        info["seal_count"] = len(seals)
        info["seal_pages"] = sorted({int(item["page"]) for item in seals})
    if include_page_texts:
        info["_page_texts"] = page_texts
    return info


def _field_matches(
    text: str, ordered: list[dict[str, Any]]
) -> list[tuple[int, int, str, str]]:
    """Non-overlapping ``(start, end, value, kind)`` matches in one line."""
    spans: list[tuple[int, int, str, str]] = []
    for field in ordered:
        value = str(field["value"])
        kind = str(field.get("kind", "token"))
        start = 0
        while True:
            idx = text.find(value, start)
            if idx < 0:
                break
            spans.append((idx, idx + len(value), value, kind))
            start = idx + len(value)
    spans.sort(key=lambda s: (s[0], -(s[1] - s[0])))
    result: list[tuple[int, int, str, str]] = []
    last_end = -1
    for span in spans:
        if span[0] >= last_end:
            result.append(span)
            last_end = span[1]
    return result


def _ocr_char_weight(ch: str) -> float:
    """Relative advance width estimate for an OCR character."""
    if ch.isspace():
        return 0.5
    code = ord(ch)
    if code < 128:
        if ch.isupper():
            return 0.62
        if ch.isalnum():
            return 0.55
        if ch in ".,:;'!|":
            return 0.28
        return 0.4
    return 1.0


def _ocr_span_x(
    x0: float, x1: float, text: str, start: int, end: int
) -> tuple[float, float] | None:
    """Map a character span in OCR line text to an x range inside its bbox.

    Whole-line OCR boxes include mixed ASCII/CJK characters with different
    advances; treating every character as equal width shifts redactions of
    headings like ``6.2 云计算安全扩展要求``.  Weight ASCII narrower than CJK
    so the sub-span lands on the right glyphs.
    """
    weights = [_ocr_char_weight(ch) for ch in text]
    total = sum(weights)
    if total <= 0 or x1 <= x0:
        return None
    start = max(0, min(start, len(text)))
    end = max(start, min(end, len(text)))
    before = sum(weights[:start])
    upto = sum(weights[:end])
    width = x1 - x0
    return x0 + width * before / total, x0 + width * upto / total


def _ocr_lines_by_page(
    ocr_result: dict[str, Any] | None,
) -> dict[int, list[dict[str, Any]]]:
    if not isinstance(ocr_result, dict):
        return {}
    pages: dict[int, list[dict[str, Any]]] = {}
    for page in ocr_result.get("pages") or []:
        try:
            page_no = int(page.get("page"))
        except (TypeError, ValueError):
            continue
        pages[page_no] = list(page.get("lines") or [])
    return pages


def _place_pdf_field_rect(
    page: Any,
    rect: Any,
    value: str,
    kind: str,
    grid: _RectGrid,
    placed: list[Any],
    draws: list[tuple[Any, str]],
    counters: dict[str, int],
    residual: set[str],
    replacement_fn: Any,
) -> None:
    if grid.intersects(rect):
        return
    text = replacement_fn(value, kind)
    try:
        page.add_redact_annot(rect, fill=(1, 1, 1))
    except Exception:  # noqa: BLE001 - 跳过无法标注的位置
        residual.add(value)
        return
    grid.add(rect)
    placed.append(rect)
    if text is not None:
        draws.append((rect, text))
    counters[value] = counters.get(value, 0) + 1


def mask_pdf(
    data: bytes,
    fields: list[dict[str, Any]],
    salt: str,
    ocr_result: dict[str, Any] | None = None,
    *,
    redact_seals: bool = False,
    seal_boxes: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    doc = _open_pdf(data)
    tokens: dict[str, dict[str, str]] = {}
    counters: dict[str, int] = {str(f["value"]): 0 for f in fields}
    cache: dict[tuple[str, str], str | None] = {}

    def replacement(value: str, kind: str) -> str | None:
        key = (value, kind)
        if key not in cache:
            if kind == "mask":
                cache[key] = None  # mask：清除原文，不写替换文本
            else:
                token = make_pdf_token(value, salt)
                tokens[token] = {"original": value, "type": "generic", "field": "doc"}
                cache[key] = token
        return cache[key]

    ordered = _ordered_fields(fields)
    ocr_pages = _ocr_lines_by_page(ocr_result)
    manual_seals = _manual_seal_rects(seal_boxes)
    from mgiaudit import doc_ocr as _doc_ocr

    total = 0
    seals_removed = 0
    seal_page_rects: dict[int, list[Any]] = {}
    seal_residual_pages = 0
    residual: set[str] = set()
    try:
        page_count = len(doc)
        for page_no, rects in manual_seals.items():
            if page_no > page_count:
                raise ValueError(
                    f"手动印章区域页码超出范围：第 {page_no} 页（共 {page_count} 页）。"
                )
            page_rect = doc[page_no - 1].rect
            for rect in rects:
                if not rect.intersects(page_rect):
                    raise ValueError(f"手动印章区域超出第 {page_no} 页页面范围。")
        for page_idx, page in enumerate(doc, 1):
            placed: list[Any] = []
            grid = _RectGrid()
            draws: list[tuple[Any, str]] = []
            raw_text = page.get_text("text")
            # A garbled text layer (broken font encoding) cannot be searched
            # by ``search_for``: use the OCR line boxes for that page instead,
            # just like an image-only scan.
            has_text = bool(raw_text.strip()) and not _doc_ocr.page_text_is_garbled(
                raw_text
            )
            seal_rects: list[Any] = []
            if redact_seals and _page_may_contain_seal(page, raw_text):
                # 自动检测红/黑/蓝/灰印章（含扫描版）；无法识别的印章区域
                # 仍可通过 seal_boxes 手动补充。
                seal_rects.extend(_detect_seals(page))
            for rect in manual_seals.get(page_idx, ()):
                clipped = rect & page.rect
                if not clipped.is_empty:
                    seal_rects.append(clipped)
            unique_seals: list[Any] = []
            for rect in seal_rects:
                if not any(
                    abs(rect.x0 - other.x0) < 0.5
                    and abs(rect.y0 - other.y0) < 0.5
                    and abs(rect.x1 - other.x1) < 0.5
                    and abs(rect.y1 - other.y1) < 0.5
                    for other in unique_seals
                ):
                    unique_seals.append(rect)
            seal_rects = unique_seals
            if seal_rects:
                seal_page_rects[page_idx] = seal_rects

            if has_text:
                for field in ordered:
                    value = str(field["value"])
                    try:
                        rects = list(page.search_for(value) or [])
                    except Exception:  # noqa: BLE001 - 单字段检索失败不影响其它字段
                        rects = []
                    for rect in rects:
                        _place_pdf_field_rect(
                            page,
                            rect,
                            value,
                            str(field.get("kind", "token")),
                            grid,
                            placed,
                            draws,
                            counters,
                            residual,
                            replacement,
                        )
            else:
                # Scanned / image-only page: locate fields using OCR line boxes.
                for line in ocr_pages.get(page_idx, []):
                    line_text = str(line.get("text") or "")
                    bbox = line.get("bbox")
                    if (
                        not line_text
                        or not isinstance(bbox, (list, tuple))
                        or len(bbox) < 4
                    ):
                        continue
                    x0, y0, x1, y1 = (float(v) for v in bbox[:4])
                    if x1 <= x0 or y1 <= y0:
                        continue
                    matches = _field_matches(line_text, ordered)
                    for start, end, value, kind in matches:
                        span_x = _ocr_span_x(x0, x1, line_text, start, end)
                        if span_x is None:
                            residual.add(value)
                            continue
                        rx0, rx1 = span_x
                        rect = _pdf_rect(
                            (
                                max(x0, rx0 - 1),
                                y0 - 1,
                                min(x1, rx1 + 1),
                                y1 + 1,
                            )
                        )
                        _place_pdf_field_rect(
                            page,
                            rect,
                            value,
                            kind,
                            grid,
                            placed,
                            draws,
                            counters,
                            residual,
                            replacement,
                        )

            seal_added = 0
            for rect in seal_rects:
                try:
                    page.add_redact_annot(rect, fill=(1, 1, 1))
                    seal_added += 1
                except Exception:  # noqa: BLE001 - 后续像素复核会报告残留
                    continue
            if placed or seal_added:
                _apply_redactions(
                    page,
                    erase_images=(not has_text) or seal_added > 0,
                    remove_graphics=seal_added > 0,
                )
                for rect, text in draws:
                    if any(rect.intersects(seal_rect) for seal_rect in seal_rects):
                        continue
                    _draw_fitted_text(page, rect, text)
            seals_removed += seal_added
            total += len(placed)
        if seal_page_rects:
            for page_idx, rects in seal_page_rects.items():
                if _seal_ink_pixels(doc[page_idx - 1], rects) > 20:
                    seal_residual_pages += 1
        if ordered:
            normalized = _normalize_pdf_text(
                "\n".join(page.get_text("text") for page in doc)
            )
            for field in ordered:
                value = str(field["value"])
                needle = _normalize_pdf_text(value)
                if needle and needle in normalized:
                    residual.add(value)
        content = doc.tobytes(garbage=4, deflate=True, deflate_images=True)
    finally:
        doc.close()
    stats = [
        {
            "value": str(f["value"]),
            "kind": str(f.get("kind", "token")),
            "replacements": counters.get(str(f["value"]), 0),
        }
        for f in fields
    ]
    return {
        "content": content,
        "tokens": tokens,
        "stats": stats,
        "total": sum(item["replacements"] for item in stats),
        "residual": sorted(residual),
        "seals_removed": seals_removed,
        "seal_residual": seal_residual_pages,
        "seal_boxes": [
            {
                "page": page_idx,
                "bbox": [
                    round(float(rect.x0), 2),
                    round(float(rect.y0), 2),
                    round(float(rect.x1), 2),
                    round(float(rect.y1), 2),
                ],
            }
            for page_idx, rects in sorted(seal_page_rects.items())
            for rect in rects
        ],
    }


def restore_pdf(data: bytes, mapping: dict[str, str]) -> dict[str, Any]:
    doc = _open_pdf(data)
    items = [
        (str(token), str(original))
        for token, original in mapping.items()
        if PDF_TOKEN_RE.fullmatch(str(token))
    ]
    replaced = 0
    try:
        for page in doc:
            placed: list[Any] = []
            grid = _RectGrid()
            draws: list[tuple[Any, str]] = []
            for token, original in items:
                try:
                    rects = list(page.search_for(token) or [])
                except Exception:  # noqa: BLE001
                    rects = []
                for rect in rects:
                    if grid.intersects(rect):
                        continue
                    try:
                        page.add_redact_annot(rect, fill=(1, 1, 1))
                    except Exception:  # noqa: BLE001 - 无法标注则跳过
                        continue
                    grid.add(rect)
                    placed.append(rect)
                    draws.append((rect, original))
                    replaced += 1
            if placed:
                _apply_redactions(page)
                for rect, original in draws:
                    try:
                        _draw_fitted_text(page, rect, original)
                    except Exception:  # noqa: BLE001 - 字体缺失等情况按原样跳过
                        continue
        content = doc.tobytes()
    finally:
        doc.close()

    unresolved = 0
    check = _open_pdf(content)
    try:
        for page in check:
            text = page.get_text("text")
            unresolved += len(PDF_TOKEN_RE.findall(text))
    finally:
        check.close()
    return {"content": content, "replaced": replaced, "unresolved": unresolved}


# ---------------------------------------------------------------------------
# Dispatchers
# ---------------------------------------------------------------------------


def inspect_document(
    data: bytes,
    file_type: str,
    include_page_texts: bool = False,
    include_seals: bool = False,
) -> dict[str, Any]:
    if file_type == "word":
        return inspect_docx(data)
    if file_type == "pdf":
        return inspect_pdf(
            data,
            include_page_texts=include_page_texts,
            include_seals=include_seals,
        )
    raise RuntimeError(f"暂不支持该文档类型：{file_type}")


def mask_document(
    data: bytes,
    file_type: str,
    fields: list[dict[str, Any]],
    salt: str,
    ocr_result: dict[str, Any] | None = None,
    *,
    redact_seals: bool = False,
    seal_boxes: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    if not data:
        raise RuntimeError("文件内容为空。")
    if file_type == "word":
        return mask_docx(data, fields, salt)
    if file_type == "pdf":
        return mask_pdf(
            data,
            fields,
            salt,
            ocr_result=ocr_result,
            redact_seals=redact_seals,
            seal_boxes=seal_boxes,
        )
    raise RuntimeError(f"暂不支持该文档类型：{file_type}")


def scan_tokens(data: bytes, file_type: str) -> set[str]:
    """Return distinct masking tokens found in a Word/PDF document."""
    if file_type == "word":
        doc = _open_docx(data)
        return set(DOC_TOKEN_RE.findall(_docx_xml_text(doc)))
    if file_type == "pdf":
        doc = _open_pdf(data)
        try:
            text = "\n".join(page.get_text("text") for page in doc)
        finally:
            doc.close()
        return set(PDF_TOKEN_RE.findall(text))
    raise RuntimeError(f"暂不支持该文档类型：{file_type}")


def restore_document(
    data: bytes, file_type: str, mapping: dict[str, str]
) -> dict[str, Any]:
    if not data:
        raise RuntimeError("文件内容为空。")
    if file_type == "word":
        return restore_docx(data, mapping)
    if file_type == "pdf":
        return restore_pdf(data, mapping)
    raise RuntimeError(f"暂不支持该文档类型：{file_type}")
