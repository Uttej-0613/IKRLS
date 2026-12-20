from __future__ import annotations
import io
from typing import Dict
from PIL import Image, ImageFilter, ImageOps


def preprocess_image(image: Image.Image) -> Image.Image:
    """Apply rotation correction, grayscale, contrast enhancement, and noise removal."""
    img = ImageOps.exif_transpose(image)
    img = img.convert("L")
    img = ImageOps.autocontrast(img)
    img = img.filter(ImageFilter.MedianFilter(size=3))
    return img


def run_ocr(image_bytes: bytes, lang: str = "eng") -> Dict:
    """
    Run OCR on image bytes with preprocessing and confidence reporting.
    Returns dict: {text, confidence, status, error}
    """
    try:
        raw_img = Image.open(io.BytesIO(image_bytes))
    except Exception as exc:
        return {"text": "", "confidence": 0.0, "status": "error", "error": f"Invalid image: {exc}"}

    if raw_img.width * raw_img.height > 12_000_000:
        return {"text": "", "confidence": 0.0, "status": "error", "error": "Image exceeds 12 megapixels."}
    processed = preprocess_image(raw_img)

    try:
        import pytesseract
        data = pytesseract.image_to_data(processed, lang=lang, output_type=pytesseract.Output.DICT, timeout=15)
        words = []
        confs = []
        for txt, conf in zip(data.get("text", []), data.get("conf", [])):
            t = (txt or "").strip()
            if t:
                words.append(t)
                try:
                    c = float(conf)
                    if c >= 0:
                        confs.append(c)
                except (ValueError, TypeError):
                    pass
        text = " ".join(words).strip()
        avg_conf = round(sum(confs) / len(confs), 2) if confs else 0.0
        return {"text": text, "confidence": avg_conf, "status": "ok", "error": None}
    except Exception as exc:
        return {
            "text": "",
            "confidence": 0.0,
            "status": "unavailable",
            "error": f"Tesseract OCR unavailable: {exc}",
        }
