"""Bounded OCR via the Tesseract executable; no network or Python wrapper needed."""
from __future__ import annotations

import csv
import io
import shutil
import subprocess
import tempfile
from pathlib import Path
from PIL import Image, ImageFilter, ImageOps

MAX_PIXELS = 12_000_000


def preprocess_image(image):
    img = ImageOps.exif_transpose(image).convert("L")
    return ImageOps.autocontrast(img).filter(ImageFilter.MedianFilter(size=3))


def run_ocr(image_bytes, lang="eng", timeout=10):
    try:
        with Image.open(io.BytesIO(image_bytes)) as raw:
            if raw.width * raw.height > MAX_PIXELS:
                raise ValueError("Image exceeds 12 megapixels.")
            processed = preprocess_image(raw)
            buf = io.BytesIO()
            processed.save(buf, format="PNG")
    except Exception:
        return {"text": "", "confidence": 0., "status": "error", "error": "Invalid image or image exceeds 12 megapixels."}
    executable = shutil.which("tesseract")
    if not executable:
        return {"text": "", "confidence": 0., "status": "unavailable", "error": "Tesseract OCR is not installed."}
    try:
        result = subprocess.run([executable, "stdin", "stdout", "-l", lang, "tsv"],
                                input=buf.getvalue(), capture_output=True, timeout=timeout, check=True)
        words, confidences = [], []
        for row in csv.DictReader(io.StringIO(result.stdout.decode("utf-8", "replace")), delimiter="\t"):
            text = (row.get("text") or "").strip()
            if not text:
                continue
            words.append(text)
            try:
                confidence = float(row["conf"])
                if confidence >= 0:
                    confidences.append(confidence)
            except (ValueError, KeyError):
                pass
        return {"text": " ".join(words), "confidence": round(sum(confidences) / len(confidences), 2) if confidences else 0.,
                "status": "ok", "error": None}
    except (OSError, subprocess.SubprocessError):
        return {"text": "", "confidence": 0., "status": "unavailable", "error": "OCR failed or timed out."}


def ocr_pdf_page(data, page, timeout=8):
    """Render one scanned PDF page in a bounded subprocess, then OCR it."""
    executable = shutil.which("pdftoppm")
    if not executable:
        return {"status": "unavailable", "text": "", "error": "Poppler is not installed."}
    try:
        with tempfile.TemporaryDirectory(prefix="ikrls-ocr-") as tmp:
            prefix = str(Path(tmp) / "page")
            subprocess.run([executable, "-f", str(page), "-l", str(page),
                            "-scale-to", "2000", "-png", "-singlefile", "-", prefix],
                           input=data, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=timeout, check=True)
            png = Path(prefix + ".png")
            if not png.is_file() or png.stat().st_size > 16 * 1024 * 1024:
                raise ValueError("Invalid PDF render.")
            return run_ocr(png.read_bytes(), timeout=timeout)
    except (ValueError, OSError, subprocess.SubprocessError):
        return {"status": "error", "text": "", "error": "PDF OCR rendering failed or timed out."}
