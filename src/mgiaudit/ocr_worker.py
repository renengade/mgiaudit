"""PP-OCRv6 OCR worker (runs inside the isolated ``.ocr-venv``).

Invoked by :mod:`mgiaudit.doc_ocr` as::

    python ocr_worker.py manifest.json result.json

The manifest lists PNG page images rendered by the main process.  Two kinds of
entries are supported:

* plain ``{"page", "path"}`` entries run the full detection + recognition
  pipeline (used for scanned / image-only pages);
* entries carrying ``"line_boxes"`` (pixel bounding boxes of text lines known
  from a PDF text layer whose embedded font encoding is broken) skip text
  detection and only crop + recognise those lines in one batch.

This worker only depends on ``rapidocr`` + ``onnxruntime`` (PP-OCRv6 models),
so it can run on a different Python version than the main application.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any


def _write_progress(progress_path: str | None, payload: dict[str, Any]) -> None:
    if not progress_path:
        return
    try:
        Path(progress_path).write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8"
        )
    except OSError:
        pass


def _recognize_line_crops(engine: Any, item: dict[str, Any]) -> list[dict[str, Any]]:
    """Recognise cropped text lines without running text detection."""
    import numpy as np
    from PIL import Image

    boxes = item.get("line_boxes") or []
    if not boxes:
        return []
    image = np.array(Image.open(item["path"]).convert("RGB"))
    height, width = image.shape[:2]
    crops: list[Any] = []
    keep: list[int] = []
    for index, raw in enumerate(boxes):
        if not isinstance(raw, (list, tuple)) or len(raw) < 4:
            continue
        x0, y0, x1, y1 = (float(v) for v in raw[:4])
        pad = 2
        left = max(0, int(x0) - pad)
        top = max(0, int(y0) - pad)
        right = min(width, int(round(x1)) + pad)
        bottom = min(height, int(round(y1)) + pad)
        if right - left < 2 or bottom - top < 2:
            continue
        crops.append(image[top:bottom, left:right])
        keep.append(index)
    if not crops:
        return []
    result = engine.recognize_txt(crops)
    texts = getattr(result, "txts", None) or ()
    scores = getattr(result, "scores", None) or ()
    lines: list[dict[str, Any]] = []
    for pos, index in enumerate(keep):
        if pos >= len(texts):
            break
        text = str(texts[pos] or "").strip()
        if not text:
            continue
        score = float(scores[pos]) if pos < len(scores) else 1.0
        lines.append({"text": text, "score": round(score, 4), "box_idx": int(index)})
    return lines


def _recognize_full_page(engine: Any, item: dict[str, Any]) -> list[dict[str, Any]]:
    result = engine(item["path"])
    texts = getattr(result, "txts", None) or ()
    boxes = getattr(result, "boxes", None)
    scores = getattr(result, "scores", None) or ()
    lines: list[dict[str, Any]] = []
    if boxes is not None:
        for idx, text in enumerate(texts):
            box = boxes[idx] if idx < len(boxes) else None
            if not text or box is None:
                continue
            score = float(scores[idx]) if idx < len(scores) else 1.0
            lines.append(
                {
                    "text": str(text),
                    "score": round(score, 4),
                    "box": [[float(x), float(y)] for x, y in box],
                }
            )
    return lines


def run(manifest_path: str, out_path: str) -> int:
    from rapidocr import RapidOCR

    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    engine = RapidOCR(params={"Global.log_level": "error"})
    progress_path = manifest.get("progress")
    items = manifest.get("images", [])
    total = len(items)
    pages: dict[str, Any] = {}
    for done, item in enumerate(items, 1):
        page_no = str(item["page"])
        try:
            if item.get("line_boxes"):
                lines = _recognize_line_crops(engine, item)
            else:
                lines = _recognize_full_page(engine, item)
        except Exception as exc:  # noqa: BLE001 - report per-page failure
            pages[page_no] = {"error": str(exc), "lines": []}
        else:
            pages[page_no] = {"lines": lines}
        _write_progress(progress_path, {"done": done, "total": total, "page": page_no})
    Path(out_path).write_text(
        json.dumps({"engine": "RapidOCR PP-OCRv6", "pages": pages}, ensure_ascii=False),
        encoding="utf-8",
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 2:
        print("usage: ocr_worker.py <manifest.json> <result.json>", file=sys.stderr)
        return 2
    return run(args[0], args[1])


if __name__ == "__main__":
    raise SystemExit(main())
