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
    raw = os.environ.get("MGIAUDIT_OCR_TIMEOUT", "600")
    try:
        return max(30.0, float(raw))
    except ValueError:
        return 600.0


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
            idx
            for idx, page in enumerate(doc, 1)
            if not page.get_text("text").strip()
        ]
    finally:
        doc.close()


def pdf_needs_ocr(data: bytes) -> bool:
    """True when at least one PDF page has no embedded text layer."""
    return bool(pdf_pages_without_text(data))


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
        manifest.write_text(
            json.dumps({"images": images}, ensure_ascii=False), encoding="utf-8"
        )
        if active is not None:
            active.set_stage("正在识别扫描版 PDF 页面（PP-OCRv6）…")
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
        try:
            if active is not None:
                active.attach_process(proc)
                attached = True
            started = time.monotonic()
            limit = _ocr_timeout()
            while proc.poll() is None:
                if active is not None:
                    active.checkpoint()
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
    """Run PP-OCRv6 only on PDF pages without an embedded text layer.

    Returns ``{"engine", "pages": [{"page", "width", "height", "lines":
    [{"text", "score", "bbox":[x0,y0,x1,y1], "quad":[[x,y]...]}]}]}``.
    All coordinates are PDF points with origin at the top-left.  ``page`` is
    the original 1-based PDF page number.
    """
    if not data:
        raise RuntimeError("PDF 内容为空。")
    pages = pdf_pages_without_text(data)
    if not pages:
        return {"engine": OCR_ENGINE_LABEL, "pages": []}
    if not ocr_available():
        raise RuntimeError(f"未找到 OCR worker 环境。\n{SETUP_HINT}")
    tmpdir: Path | None = None
    try:
        images, geometry = _render_pdf_pages(data, pages)
        if not images:
            return {"engine": OCR_ENGINE_LABEL, "pages": []}
        # Images live in a temp dir created by _render_pdf_pages; keep a handle
        # to clean it up after the worker finishes.
        tmpdir = Path(images[0]["path"]).parent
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
                        [float(pt[0]) * scale_x, float(pt[1]) * scale_y] for pt in box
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
                segments.append(
                    {"kind": "page", "label": label, "text": cleaned[:600]}
                )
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
