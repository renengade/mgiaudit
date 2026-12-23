"""PP-OCRv6 OCR worker (runs inside the isolated ``.ocr-venv``).

Invoked by :mod:`mgiaudit.doc_ocr` as::

    python ocr_worker.py manifest.json result.json

The manifest lists PNG page images rendered by the main process.  This
worker only depends on ``rapidocr`` + ``onnxruntime`` (PP-OCRv6 models), so it
can run on a different Python version than the main application.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any


def run(manifest_path: str, out_path: str) -> int:
    from rapidocr import RapidOCR

    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    engine = RapidOCR(params={"Global.log_level": "error"})
    pages: dict[str, Any] = {}
    for item in manifest.get("images", []):
        page_no = str(item["page"])
        try:
            result = engine(item["path"])
        except Exception as exc:  # noqa: BLE001 - report per-page failure
            pages[page_no] = {"error": str(exc), "lines": []}
            continue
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
        pages[page_no] = {"lines": lines}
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
