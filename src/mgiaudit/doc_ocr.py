"""Scanned-PDF OCR support via an isolated PP-OCRv6 worker.

The main application runs on Python 3.15, while ``onnxruntime`` has no
CPython 3.15 wheels yet.  OCR therefore runs in a separate Python 3.12
virtual environment (``.ocr-venv`` by default) using RapidOCR with PP-OCRv6
ONNX models:

    uv venv --python 3.12 .ocr-venv
    uv pip install --python .ocr-venv/bin/python rapidocr onnxruntime

Each PDF page is checked for an embedded text layer first: text pages are
parsed directly by PyMuPDF, while only image-only/missing-text pages are
rendered by PyMuPDF to temporary PNG files for the OCR worker.  The worker
returns line boxes in pixel coordinates and this module maps them back to PDF
point coordinates.  Results are cached in memory by document hash so the
upload preview and the masking run do not OCR twice.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import time
import tempfile
from collections import OrderedDict
from pathlib import Path
from typing import Any

from mgiaudit.paths import PACKAGE_DIR, REPO_ROOT

PROJECT_ROOT = REPO_ROOT

OCR_ENGINE_LABEL = "RapidOCR PP-OCRv6 (small)"
WORKER_SCRIPT = PACKAGE_DIR / "ocr_worker.py"
DEFAULT_DPI = 200
MAX_CACHE_ENTRIES = 6
_OCR_CACHE: OrderedDict[str, dict[str, Any]] = OrderedDict()

SETUP_HINT = (
    "请先安装 OCR worker：\n"
    "  uv venv --python 3.12 .ocr-venv\n"
    "  uv pip install --python .ocr-venv/bin/python rapidocr onnxruntime"
)


def ocr_python_path() -> Path | None:
    """Locate the isolated OCR virtualenv interpreter."""
    override = os.environ.get("MGIAUDIT_OCR_PYTHON")
    candidates: list[Path] = []
    if override:
        candidates.append(Path(override).expanduser())
    candidates.extend(
        [
            PROJECT_ROOT / ".ocr-venv" / "bin" / "python",
            PROJECT_ROOT / ".ocr-venv" / "Scripts" / "python.exe",
            PROJECT_ROOT / ".venv-ocr" / "bin" / "python",
            PROJECT_ROOT / ".venv-ocr" / "Scripts" / "python.exe",
        ]
    )
    for path in candidates:
        if path.is_file():
            return path
    return None


def ocr_available() -> bool:
    return ocr_python_path() is not None and WORKER_SCRIPT.is_file()


def setup_command() -> str:
    return (
        f"cd {PROJECT_ROOT} && uv venv --python 3.12 .ocr-venv && "
        "uv pip install --python .ocr-venv/bin/python rapidocr onnxruntime"
    )


def _ocr_dpi() -> int:
    raw = os.environ.get("MGIAUDIT_OCR_DPI", str(DEFAULT_DPI))
    try:
        value = int(raw)
    except ValueError:
        value = DEFAULT_DPI
    return max(96, min(value, 400))


def _ocr_timeout() -> float:
    raw = os.environ.get("MGIAUDIT_OCR_TIMEOUT", "1800")
    try:
        return max(30.0, float(raw))
    except ValueError:
        return 1800.0


def _cache_key(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def pdf_has_text(data: bytes) -> bool:
    """True when the PDF already exposes a non-empty embedded text layer."""
    try:
        import pymupdf
    except ImportError:  # pragma: no cover
        return False
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception:  # noqa: BLE001
        return False
    try:
        return any(page.get_text("text").strip() for page in doc)
    finally:
        doc.close()


def pdf_pages_without_text(data: bytes) -> list[int]:
    """Return the 1-based PDF pages that have no embedded text layer.

    Page-level decisions let text pages skip rendering/OCR while mixed PDFs
    still OCR only their scanned/image-only pages.
    """
    try:
        import pymupdf
    except ImportError:  # pragma: no cover
        return []
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception:  # noqa: BLE001
        return []
    try:
        return [
            idx for idx, page in enumerate(doc, 1) if not page.get_text("text").strip()
        ]
    finally:
        doc.close()


def pdf_needs_ocr(data: bytes) -> bool:
    """True when at least one PDF page has no embedded text layer."""
    return bool(pdf_pages_without_text(data))


# Characters that almost never appear in healthy Chinese/English document text
# but dominate PDFs whose embedded fonts have broken ToUnicode / custom
# encodings (the extracted text turns into punctuation soup such as
# ``!"#$%&`` or random ASCII runs).
_GARBLED_PUNCT = frozenset("!\"#$&'*+<=>?@^_`{|}~\\")


def page_text_is_garbled(text: str) -> bool:
    """Heuristic: True when an embedded text layer is unusable garbage.

    Some PDFs (notably GB standard drafts produced by DocGen / Founder font
    subsets) expose a non-empty text layer whose characters are mapped to
    random glyph ids, and the fonts have no usable Unicode mapping.  Real text
    essentially never consists of dense runs of ASCII punctuation, so a high
    ratio of such characters is a reliable signal.
    """
    compact = "".join(str(text or "").split())
    n = len(compact)
    if n < 24:
        return False
    suspicious = sum(1 for ch in compact if ch in _GARBLED_PUNCT) / n
    if suspicious >= 0.08:
        return True
    cjk = sum(1 for ch in compact if 0x4E00 <= ord(ch) <= 0x9FFF) / n
    ascii_punct = (
        sum(1 for ch in compact if 33 <= ord(ch) < 127 and not ch.isalnum()) / n
    )
    return ascii_punct >= 0.25 and cjk < 0.05


def _page_is_blank(page: Any) -> bool:
    """A page with no text, images or vector drawings (pure white)."""
    try:
        if page.get_images(full=True):
            return False
        if page.get_drawings():
            return False
    except Exception:  # noqa: BLE001 - treat unknown as non-blank
        return False
    return True


def pdf_garbled_pages(data: bytes) -> list[int]:
    """1-based pages whose embedded text layer is garbled/unusable."""
    try:
        import pymupdf
    except ImportError:  # pragma: no cover
        return []
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception:  # noqa: BLE001
        return []
    try:
        return [
            idx
            for idx, page in enumerate(doc, 1)
            if page_text_is_garbled(page.get_text("text"))
        ]
    finally:
        doc.close()


def pdf_pages_requiring_ocr(data: bytes) -> list[int]:
    """Pages whose text layer is missing or garbled (blank pages included).

    Callers deciding whether a PDF needs OCR at all use this; the OCR run
    itself additionally skips truly blank pages via ``pdf_pages_needing_ocr``.
    """
    try:
        import pymupdf
    except ImportError:  # pragma: no cover
        return []
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception:  # noqa: BLE001
        return []
    try:
        pages: list[int] = []
        for idx, page in enumerate(doc, 1):
            text = page.get_text("text")
            if not text.strip() or page_text_is_garbled(text):
                pages.append(idx)
        return pages
    finally:
        doc.close()


def pdf_pages_needing_ocr(data: bytes) -> list[int]:
    """Pages that actually need OCR: missing/garbled text layer, not blank."""
    try:
        import pymupdf
    except ImportError:  # pragma: no cover
        return []
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception:  # noqa: BLE001
        return []
    try:
        pages: list[int] = []
        for idx, page in enumerate(doc, 1):
            text = page.get_text("text")
            if text.strip():
                if page_text_is_garbled(text):
                    pages.append(idx)
            elif not _page_is_blank(page):
                pages.append(idx)
        return pages
    finally:
        doc.close()


def _merge_line_boxes(
    raw: list[tuple[float, float, float, float]],
) -> list[list[float]]:
    """Merge text-layer line fragments that sit on the same visual line.

    Garbled PDFs often split one printed line into several overlapping text
    runs; grouping by vertical centre (and keeping a column gap limit) yields
    one crop box per visual line.
    """
    items = sorted(raw, key=lambda b: ((b[1] + b[3]) / 2.0, b[0]))
    groups: list[dict[str, float]] = []
    for x0, y0, x1, y1 in items:
        yc = (y0 + y1) / 2.0
        height = max(1e-3, y1 - y0)
        matched: dict[str, float] | None = None
        for group in reversed(groups[-6:]):
            gy = (group["y0"] + group["y1"]) / 2.0
            gh = max(1e-3, group["y1"] - group["y0"])
            if abs(yc - gy) > max(height, gh) * 0.4:
                continue
            gap = x0 - group["x1"] if x0 >= group["x1"] else group["x0"] - x1
            if gap <= 30.0:
                matched = group
                break
        if matched is None:
            groups.append({"x0": x0, "y0": y0, "x1": x1, "y1": y1})
        else:
            matched["x0"] = min(matched["x0"], x0)
            matched["y0"] = min(matched["y0"], y0)
            matched["x1"] = max(matched["x1"], x1)
            matched["y1"] = max(matched["y1"], y1)
    groups.sort(key=lambda g: ((g["y0"] + g["y1"]) / 2.0, g["x0"]))
    return [[g["x0"], g["y0"], g["x1"], g["y1"]] for g in groups]


def _garbled_line_boxes(data: bytes, pages: list[int]) -> dict[int, list[list[float]]]:
    """Text-layer line boxes (PDF points) for garbled pages.

    The glyph positions in a broken text layer are still accurate even though
    the extracted characters are garbage, so they can guide OCR: only the line
    crops need recognition (no full-page detection).
    """
    if not pages:
        return {}
    import pymupdf

    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception:  # noqa: BLE001
        return {}
    out: dict[int, list[list[float]]] = {}
    try:
        for page_no in pages:
            if page_no < 1 or page_no > doc.page_count:
                continue
            page = doc[page_no - 1]
            raw: list[tuple[float, float, float, float]] = []
            try:
                payload = page.get_text("dict")
            except Exception:  # noqa: BLE001
                continue
            for block in payload.get("blocks") or []:
                if block.get("type") != 0:
                    continue
                for line in block.get("lines") or []:
                    spans = line.get("spans") or []
                    text = "".join(str(sp.get("text") or "") for sp in spans).strip()
                    bbox = line.get("bbox")
                    if not text or not isinstance(bbox, (list, tuple)) or len(bbox) < 4:
                        continue
                    x0, y0, x1, y1 = (float(v) for v in bbox[:4])
                    if x1 <= x0 or y1 <= y0:
                        continue
                    raw.append((x0, y0, x1, y1))
            boxes = _merge_line_boxes(raw)
            if boxes:
                out[page_no] = boxes
    finally:
        doc.close()
    return out


def _render_pdf_pages(
    data: bytes, pages: list[int]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Render only ``pages`` (1-based) to PNG; return (manifest pages, geometry)."""
    import pymupdf

    dpi = _ocr_dpi()
    tmpdir = Path(tempfile.mkdtemp(prefix="mgiaudit-ocr-"))
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:
        shutil.rmtree(tmpdir, ignore_errors=True)
        raise RuntimeError(f"无法打开 PDF 进行 OCR：{exc}") from exc
    images: list[dict[str, Any]] = []
    geometry: list[dict[str, Any]] = []
    try:
        if doc.page_count == 0:
            raise RuntimeError("PDF 没有页面。")
        for page_no in pages:
            idx = int(page_no)
            if idx < 1 or idx > doc.page_count:
                continue
            page = doc[idx - 1]
            pix = page.get_pixmap(dpi=dpi, alpha=False)
            path = tmpdir / f"page_{idx}.png"
            pix.save(str(path))
            images.append({"page": idx, "path": str(path)})
            geometry.append(
                {
                    "page": idx,
                    "pixel_width": pix.width,
                    "pixel_height": pix.height,
                    "point_width": float(page.rect.width),
                    "point_height": float(page.rect.height),
                }
            )
    except Exception as exc:
        shutil.rmtree(tmpdir, ignore_errors=True)
        raise RuntimeError(f"PDF 页面渲染失败：{exc}") from exc
    finally:
        doc.close()
    return images, geometry


def _run_worker(images: list[dict[str, Any]]) -> dict[str, Any]:
    python = ocr_python_path()
    if python is None:
        raise RuntimeError(f"未找到 OCR worker 环境。\n{SETUP_HINT}")
    try:
        from mgiaudit.desktop import jobs as desktop_jobs
    except Exception:  # noqa: BLE001
        desktop_jobs = None
    active = desktop_jobs.current_job() if desktop_jobs is not None else None
    with tempfile.TemporaryDirectory(prefix="mgiaudit-ocr-job-") as tmp:
        work = Path(tmp)
        manifest = work / "manifest.json"
        result = work / "result.json"
        progress = work / "progress.json"
        manifest.write_text(
            json.dumps(
                {"images": images, "progress": str(progress)}, ensure_ascii=False
            ),
            encoding="utf-8",
        )
        if active is not None:
            active.set_stage("正在识别 PDF 页面文字（PP-OCRv6）…")
        try:
            proc = subprocess.Popen(
                [str(python), str(WORKER_SCRIPT), str(manifest), str(result)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env={
                    **os.environ,
                    "PYTHONIOENCODING": "utf-8",
                    "OMP_NUM_THREADS": os.environ.get("OMP_NUM_THREADS", "4"),
                },
            )
        except OSError as exc:
            raise RuntimeError(f"无法启动 OCR worker：{exc}") from exc
        attached = False
        progress_key = ""
        try:
            if active is not None:
                active.attach_process(proc)
                attached = True
            started = time.monotonic()
            limit = _ocr_timeout()
            while proc.poll() is None:
                if active is not None:
                    active.checkpoint()
                    try:
                        raw_progress = progress.read_text(encoding="utf-8")
                    except OSError:
                        raw_progress = ""
                    if raw_progress and raw_progress != progress_key:
                        progress_key = raw_progress
                        try:
                            info = json.loads(raw_progress)
                            done = int(info.get("done") or 0)
                            total = int(info.get("total") or 0)
                            page_no = int(info.get("page") or 0)
                        except (TypeError, ValueError):
                            pass
                        else:
                            if total > 0:
                                page_text = f"（第 {page_no} 页）" if page_no else ""
                                active.set_stage(
                                    f"正在识别 PDF 文字 {done}/{total} 页"
                                    f"{page_text}（PP-OCRv6）…"
                                )
                if time.monotonic() - started > limit:
                    proc.kill()
                    try:
                        proc.communicate(timeout=5)
                    except Exception:  # noqa: BLE001
                        pass
                    raise RuntimeError("OCR 识别超时，文档可能过大或页数过多。")
                time.sleep(0.06)
            stdout, stderr = proc.communicate()
        except Exception:
            if proc.poll() is None:
                try:
                    proc.kill()
                except OSError:
                    pass
                try:
                    proc.communicate(timeout=3)
                except Exception:  # noqa: BLE001
                    pass
            raise
        finally:
            if attached and active is not None:
                active.detach_process(proc)
        if proc.returncode != 0 or not result.is_file():
            tail = (stderr or stdout or "").strip().splitlines()[-6:]
            detail = "；".join(tail) or f"退出码 {proc.returncode}"
            raise RuntimeError(f"OCR 识别失败：{detail}")
        try:
            return json.loads(result.read_text(encoding="utf-8"))
        except Exception as exc:
            raise RuntimeError(f"OCR 结果解析失败：{exc}") from exc


def ocr_pdf(data: bytes) -> dict[str, Any]:
    """Run PP-OCRv6 on PDF pages without a usable embedded text layer.

    Pages whose text layer is missing (image-only scans) run the full
    detection + recognition pipeline; pages whose text layer is present but
    garbled (broken font encoding) are recognised line-by-line using the
    accurate text-layer line boxes, which skips text detection and is much
    faster.  Truly blank pages are skipped.

    Returns ``{"engine", "pages": [{"page", "width", "height", "lines":
    [{"text", "score", "bbox":[x0,y0,x1,y1], "quad":[[x,y]...]}]}]}``.
    All coordinates are PDF points with origin at the top-left.  ``page`` is
    the original 1-based PDF page number.
    """
    if not data:
        raise RuntimeError("PDF 内容为空。")
    return _run_ocr_pages(data, pdf_pages_needing_ocr(data))


def ocr_pdf_preview(data: bytes, limit: int = 4) -> dict[str, Any]:
    """OCR only a small sample of the pages that need OCR (fast preview).

    Used for the upload preview of long documents: gives sample text /
    candidate fields quickly; the full OCR runs when masking.
    """
    if not data:
        raise RuntimeError("PDF 内容为空。")
    pages = pdf_pages_needing_ocr(data)
    limit = max(1, int(limit))
    if len(pages) <= limit:
        return _run_ocr_pages(data, pages)
    return _run_ocr_pages(data, pages[:limit])


def _run_ocr_pages(data: bytes, pages: list[int]) -> dict[str, Any]:
    if not pages:
        return {"engine": OCR_ENGINE_LABEL, "pages": []}
    if not ocr_available():
        raise RuntimeError(f"未找到 OCR worker 环境。\n{SETUP_HINT}")
    garbled = set(pdf_garbled_pages(data)) & set(pages)
    line_boxes = _garbled_line_boxes(data, sorted(garbled)) if garbled else {}
    tmpdir: Path | None = None
    try:
        images, geometry = _render_pdf_pages(data, pages)
        if not images:
            return {"engine": OCR_ENGINE_LABEL, "pages": []}
        # Images live in a temp dir created by _render_pdf_pages; keep a handle
        # to clean it up after the worker finishes.
        tmpdir = Path(images[0]["path"]).parent
        if line_boxes:
            geo_by_page = {int(item["page"]): item for item in geometry}
            for entry in images:
                page_no = int(entry.get("page") or 0)
                boxes = line_boxes.get(page_no)
                geo = geo_by_page.get(page_no)
                if not boxes or geo is None:
                    continue
                scale_x = float(geo["pixel_width"]) / max(
                    1e-6, float(geo["point_width"])
                )
                scale_y = float(geo["pixel_height"]) / max(
                    1e-6, float(geo["point_height"])
                )
                entry["line_boxes"] = [
                    [b[0] * scale_x, b[1] * scale_y, b[2] * scale_x, b[3] * scale_y]
                    for b in boxes
                ]
        raw = _run_worker(images)
    finally:
        if tmpdir is not None:
            shutil.rmtree(tmpdir, ignore_errors=True)

    raw_pages = raw.get("pages") or {}
    result_pages: list[dict[str, Any]] = []
    for geo in geometry:
        page_no = int(geo["page"])
        scale_x = geo["point_width"] / max(1, geo["pixel_width"])
        scale_y = geo["point_height"] / max(1, geo["pixel_height"])
        entry = raw_pages.get(str(page_no)) or raw_pages.get(page_no) or {}
        lines: list[dict[str, Any]] = []
        if page_no in line_boxes:
            source_boxes = line_boxes[page_no]
            for line in entry.get("lines") or []:
                try:
                    index = int(line.get("box_idx"))
                except (TypeError, ValueError):
                    continue
                if index < 0 or index >= len(source_boxes):
                    continue
                text = str(line.get("text") or "").strip()
                if not text:
                    continue
                b = source_boxes[index]
                lines.append(
                    {
                        "text": text,
                        "score": float(line.get("score") or 0.0),
                        "bbox": [float(b[0]), float(b[1]), float(b[2]), float(b[3])],
                        "quad": [
                            [float(b[0]), float(b[1])],
                            [float(b[2]), float(b[1])],
                            [float(b[2]), float(b[3])],
                            [float(b[0]), float(b[3])],
                        ],
                    }
                )
        else:
            for line in entry.get("lines") or []:
                box = line.get("box") or []
                if len(box) < 4:
                    continue
                xs = [float(pt[0]) * scale_x for pt in box]
                ys = [float(pt[1]) * scale_y for pt in box]
                bbox = [min(xs), min(ys), max(xs), max(ys)]
                lines.append(
                    {
                        "text": str(line.get("text") or ""),
                        "score": float(line.get("score") or 0.0),
                        "bbox": bbox,
                        "quad": [
                            [float(pt[0]) * scale_x, float(pt[1]) * scale_y]
                            for pt in box
                        ],
                    }
                )
        result_pages.append(
            {
                "page": page_no,
                "width": geo["point_width"],
                "height": geo["point_height"],
                "lines": lines,
                "error": entry.get("error"),
            }
        )
    return {"engine": OCR_ENGINE_LABEL, "pages": result_pages}


def ocr_pdf_cached(data: bytes) -> dict[str, Any]:
    key = _cache_key(data)
    cached = _OCR_CACHE.get(key)
    if cached is not None:
        _OCR_CACHE.move_to_end(key)
        return cached
    result = ocr_pdf(data)
    _OCR_CACHE[key] = result
    while len(_OCR_CACHE) > MAX_CACHE_ENTRIES:
        _OCR_CACHE.popitem(last=False)
    return result


def clear_cache() -> None:
    _OCR_CACHE.clear()


def ocr_pdf_json(data: bytes) -> str:
    """Debug helper: run OCR and return JSON text."""
    return json.dumps(ocr_pdf_cached(data), ensure_ascii=False, indent=2)


def build_pdf_info(result: dict[str, Any]) -> dict[str, Any]:
    """Convert an OCR result into the same info shape as ``inspect_pdf``."""
    from mgiaudit.doc_mask import _auto_candidates

    segments: list[dict[str, Any]] = []
    page_texts: list[str] = []
    for page in result.get("pages") or []:
        text = "\n".join(
            str(line.get("text") or "")
            for line in page.get("lines") or []
            if str(line.get("text") or "").strip()
        )
        page_texts.append(text)
        if text.strip():
            segments.append(
                {
                    "kind": "page",
                    "label": f"第 {int(page['page'])} 页（OCR）",
                    "text": text[:600],
                }
            )
    full_text = "\n".join(page_texts)
    applied = bool(full_text.strip())
    return {
        "file_type": "pdf",
        "segments": segments,
        "segment_count": len(segments),
        "text": full_text,
        "candidates": _auto_candidates(full_text),
        "ocr_applied": applied,
        "ocr_engine": str(result.get("engine") or OCR_ENGINE_LABEL),
        "ocr_pages": len(result.get("pages") or []),
    }


def merge_pdf_info(
    info: dict[str, Any],
    result: dict[str, Any],
    page_texts: list[tuple[int, str]] | None = None,
) -> dict[str, Any]:
    """Merge OCR results for image-only pages into ``inspect_pdf`` info.

    ``page_texts`` is the ordered ``[(page_no, embedded_text), ...]`` from
    ``doc_mask.inspect_pdf(..., include_page_texts=True)``; OCR text replaces
    only the missing pages and all segments stay in original page order.
    """
    from mgiaudit.doc_mask import _auto_candidates

    ocr_pages = list(result.get("pages") or [])
    ocr_by_page: dict[int, str] = {}
    ocr_errors: list[str] = []
    for page in ocr_pages:
        try:
            page_no = int(page.get("page"))
        except (TypeError, ValueError):
            continue
        text = "\n".join(
            str(line.get("text") or "")
            for line in page.get("lines") or []
            if str(line.get("text") or "").strip()
        )
        ocr_by_page[page_no] = text
        error = page.get("error")
        if error:
            ocr_errors.append(f"第 {page_no} 页：{error}")
    ocr_applied = any(text.strip() for text in ocr_by_page.values())

    segments: list[dict[str, Any]] = []
    texts: list[str] = []
    seen: set[int] = set()
    if page_texts is not None:
        for raw_page_no, raw_text in page_texts:
            try:
                page_no = int(raw_page_no)
            except (TypeError, ValueError):
                continue
            seen.add(page_no)
            if page_no in ocr_by_page:
                page_text = ocr_by_page[page_no]
                label = f"第 {page_no} 页（OCR）"
            else:
                page_text = str(raw_text or "")
                label = f"第 {page_no} 页"
            texts.append(page_text)
            cleaned = page_text.strip()
            if cleaned:
                segments.append({"kind": "page", "label": label, "text": cleaned[:600]})
    for page_no in sorted(k for k in ocr_by_page if k not in seen):
        page_text = ocr_by_page[page_no]
        texts.append(page_text)
        cleaned = page_text.strip()
        if cleaned:
            segments.append(
                {
                    "kind": "page",
                    "label": f"第 {page_no} 页（OCR）",
                    "text": cleaned[:600],
                }
            )
    if page_texts is None:
        # Fallback for callers that only have the base info: keep existing
        # text segments first, then append the OCR pages.
        base_segments = list(info.get("segments") or [])
        base_text = str(info.get("text") or "")
        segments = base_segments + [
            seg
            for seg in segments
            if not any(
                seg.get("label") == old.get("label")
                and seg.get("text") == old.get("text")
                for old in base_segments
            )
        ]
        texts = ([base_text] if base_text else []) + texts
    full_text = "\n".join(texts)
    merged = dict(info)
    merged.update(
        {
            "file_type": "pdf",
            "segments": segments,
            "segment_count": len(segments),
            "text": full_text,
            "candidates": _auto_candidates(full_text),
            "ocr_applied": ocr_applied,
            "ocr_engine": str(result.get("engine") or OCR_ENGINE_LABEL),
            "ocr_pages": len(ocr_pages),
        }
    )
    if ocr_errors:
        merged["ocr_page_errors"] = ocr_errors
    return merged
