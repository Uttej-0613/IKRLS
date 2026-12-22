"""Layered OCR and multimodal document extraction for IKRLS.

Layer 1 (local, offline): Tesseract OCR with adaptive preprocessing,
handwriting-safe mode, orientation transpose, retries, and error classification.
Layer 2 (opt-in, external AI): Gemini multimodal extraction for handwritten
notes, diagrams, tables, and complex scanned pages.
"""
from __future__ import annotations

import base64
import csv
import io
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from PIL import Image, ImageEnhance, ImageFilter, ImageOps

log = logging.getLogger(__name__)

MAX_PIXELS = int(os.getenv("IKRLS_OCR_MAX_PIXELS", "16000000"))
MAX_RENDER_BYTES = 20 * 1024 * 1024
DEFAULT_OCR_TIMEOUT = int(os.getenv("IKRLS_OCR_PAGE_TIMEOUT_SEC", "15"))

# Standardized error classification codes
ERR_MISSING_DEP = "missing_dependency"
ERR_TIMEOUT = "timeout"
ERR_CORRUPTED = "corrupted_document"
ERR_EMPTY = "empty_output"
ERR_LOW_QUALITY = "low_quality_extraction"
ERR_RENDER = "pdf_render_error"
ERR_AUTH = "auth_error"
ERR_QUOTA = "quota_exhausted"
ERR_INVALID_MODEL = "invalid_model"
ERR_PROVIDER = "provider_error"
ERR_LIMIT = "resource_limit"


def check_ocr_capabilities() -> dict[str, Any]:
    """Report locally installed OCR, PDF rendering, and Office conversion tools."""
    tesseract = shutil.which("tesseract")
    pdftoppm = shutil.which("pdftoppm")
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    langs: list[str] = []
    if tesseract:
        try:
            res = subprocess.run(
                [tesseract, "--list-langs"],
                capture_output=True,
                timeout=5,
                check=False,
            )
            lines = res.stdout.decode("utf-8", "replace").splitlines()
            langs = [ln.strip() for ln in lines if ln.strip() and not ln.startswith("List of")]
        except (OSError, subprocess.SubprocessError):
            langs = []
    return {
        "tesseract_available": bool(tesseract),
        "tesseract_langs": langs,
        "poppler_available": bool(pdftoppm),
        "libreoffice_available": bool(soffice),
    }


def preprocess_image(image: Image.Image, handwriting_safe: bool = False) -> Image.Image:
    """Prepare an image for OCR while respecting handwriting stroke preservation."""
    img = ImageOps.exif_transpose(image).convert("L")
    # Gently upscale low-resolution scans so Tesseract reads small text better.
    min_dim = min(img.width, img.height)
    max_dim = max(img.width, img.height)
    if max_dim < 1400 and min_dim > 0 and img.width * img.height * 4 <= MAX_PIXELS:
        scale = min(2.0, 1800 / max(max_dim, 1))
        if scale > 1.15:
            img = img.resize(
                (int(img.width * scale), int(img.height * scale)),
                Image.Resampling.LANCZOS,
            )
    img = ImageOps.autocontrast(img, cutoff=1)
    if handwriting_safe:
        # Preserve thin pen strokes: light contrast & sharpness, NO MedianFilter.
        img = ImageEnhance.Contrast(img).enhance(1.35)
        img = ImageEnhance.Sharpness(img).enhance(1.2)
        return img
    return img.filter(ImageFilter.MedianFilter(size=3))


def run_ocr(
    image_bytes: bytes,
    lang: str = "eng",
    timeout: int | None = None,
    handwriting_safe: bool = False,
    retries: int = 1,
) -> dict[str, Any]:
    """Run Tesseract OCR on image bytes with adaptive preprocessing and error codes."""
    timeout = timeout if timeout is not None else DEFAULT_OCR_TIMEOUT
    try:
        with Image.open(io.BytesIO(image_bytes)) as raw:
            if raw.width * raw.height > MAX_PIXELS:
                return {
                    "text": "",
                    "confidence": 0.0,
                    "status": "error",
                    "error_type": ERR_LIMIT,
                    "error": f"Image exceeds {MAX_PIXELS // 1_000_000} megapixels.",
                }
            processed = preprocess_image(raw, handwriting_safe=handwriting_safe)
            buf = io.BytesIO()
            processed.save(buf, format="PNG")
            png_bytes = buf.getvalue()
    except Exception:
        return {
            "text": "",
            "confidence": 0.0,
            "status": "error",
            "error_type": ERR_CORRUPTED,
            "error": "Invalid or corrupted image data.",
        }

    executable = shutil.which("tesseract")
    if not executable:
        return {
            "text": "",
            "confidence": 0.0,
            "status": "unavailable",
            "error_type": ERR_MISSING_DEP,
            "error": "Tesseract OCR is not installed.",
        }

    # Use PSM 6 (uniform text block) for handwriting-safe passes, PSM 3 (auto) otherwise.
    psm = "6" if handwriting_safe else "3"
    cmd = [executable, "stdin", "stdout", "-l", lang, "--psm", psm, "tsv"]
    last_err: tuple[str, str] = (ERR_PROVIDER, "OCR failed.")
    for attempt in range(max(1, retries + 1)):
        try:
            result = subprocess.run(
                cmd,
                input=png_bytes,
                env={**os.environ, "OMP_THREAD_LIMIT": os.getenv("IKRLS_OCR_THREADS", "1")},
                capture_output=True,
                timeout=max(1, timeout),
                check=True,
            )
            words: list[str] = []
            confidences: list[float] = []
            for row in csv.DictReader(
                io.StringIO(result.stdout.decode("utf-8", "replace")), delimiter="\t"
            ):
                text = (row.get("text") or "").strip()
                if not text:
                    continue
                words.append(text)
                try:
                    conf = float(row["conf"])
                    if conf >= 0:
                        confidences.append(conf)
                except (ValueError, KeyError):
                    pass
            avg_conf = round(sum(confidences) / len(confidences), 2) if confidences else 0.0
            joined = " ".join(words)
            return {
                "text": joined,
                "confidence": avg_conf,
                "status": "ok",
                "extraction_method": "tesseract_handwriting" if handwriting_safe else "tesseract",
                "error": None,
                "error_type": None if joined else ERR_EMPTY,
            }
        except subprocess.TimeoutExpired:
            last_err = (ERR_TIMEOUT, f"OCR timed out after {timeout}s.")
        except subprocess.CalledProcessError as exc:
            stderr = (exc.stderr or b"").decode("utf-8", "replace").strip()
            if "error opening data file" in stderr.lower() or "failed loading language" in stderr.lower():
                return {
                    "text": "",
                    "confidence": 0.0,
                    "status": "unavailable",
                    "error_type": ERR_MISSING_DEP,
                    "error": f"Tesseract language data '{lang}' is missing.",
                }
            last_err = (ERR_RENDER, f"Tesseract failed: {stderr[:160] or 'unknown error'}.")
        except OSError as exc:
            return {
                "text": "",
                "confidence": 0.0,
                "status": "unavailable",
                "error_type": ERR_MISSING_DEP,
                "error": f"Could not execute Tesseract: {exc}",
            }
    return {
        "text": "",
        "confidence": 0.0,
        "status": "unavailable" if last_err[0] == ERR_TIMEOUT else "error",
        "error_type": last_err[0],
        "error": last_err[1],
    }


def render_pdf_page(
    data: bytes | None,
    page: int,
    timeout: int | None = None,
    scale_to: int = 2000,
    pdf_path: Path | None = None,
) -> tuple[bytes | None, dict[str, Any] | None]:
    """Render a single PDF page to PNG bytes. Prefer passing a pre-written pdf_path."""
    timeout = timeout if timeout is not None else DEFAULT_OCR_TIMEOUT
    executable = shutil.which("pdftoppm")
    if not executable:
        return None, {
            "status": "unavailable",
            "text": "",
            "confidence": 0.0,
            "error_type": ERR_MISSING_DEP,
            "error": "Poppler (pdftoppm) is not installed.",
        }
    try:
        with tempfile.TemporaryDirectory(prefix="ikrls-ocr-") as tmp:
            prefix = str(Path(tmp) / "page")
            if pdf_path is not None and pdf_path.is_file():
                subprocess.run(
                    [
                        executable,
                        "-f", str(page),
                        "-l", str(page),
                        "-scale-to", str(scale_to),
                        "-png",
                        "-singlefile",
                        str(pdf_path),
                        prefix,
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    timeout=max(1, timeout),
                    check=True,
                )
            elif data is not None:
                subprocess.run(
                    [
                        executable,
                        "-f", str(page),
                        "-l", str(page),
                        "-scale-to", str(scale_to),
                        "-png",
                        "-singlefile",
                        "-",
                        prefix,
                    ],
                    input=data,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    timeout=max(1, timeout),
                    check=True,
                )
            else:
                return None, {
                    "status": "error",
                    "text": "",
                    "confidence": 0.0,
                    "error_type": ERR_CORRUPTED,
                    "error": "No PDF data provided for rendering.",
                }
            png = Path(prefix + ".png")
            if not png.is_file() or png.stat().st_size == 0 or png.stat().st_size > MAX_RENDER_BYTES:
                return None, {
                    "status": "error",
                    "text": "",
                    "confidence": 0.0,
                    "error_type": ERR_RENDER,
                    "error": f"PDF page {page} rendered an invalid or oversized image.",
                }
            return png.read_bytes(), None
    except subprocess.TimeoutExpired:
        return None, {
            "status": "error",
            "text": "",
            "confidence": 0.0,
            "error_type": ERR_TIMEOUT,
            "error": f"PDF page {page} rendering timed out after {timeout}s.",
        }
    except (ValueError, OSError, subprocess.SubprocessError):
        return None, {
            "status": "error",
            "text": "",
            "confidence": 0.0,
            "error_type": ERR_RENDER,
            "error": f"PDF page {page} rendering failed.",
        }


def ocr_pdf_page(
    data: bytes,
    page: int,
    timeout: int | None = None,
    pdf_path: Path | None = None,
    handwriting_safe: bool = False,
    scale_to: int = 2000,
) -> dict[str, Any]:
    """Render one scanned PDF page in a bounded subprocess, then OCR it."""
    png_bytes, err = render_pdf_page(data, page, timeout=timeout, scale_to=scale_to, pdf_path=pdf_path)
    if err is not None:
        return err
    result = run_ocr(png_bytes, timeout=timeout, handwriting_safe=handwriting_safe)
    # If standard OCR produced very low confidence or no text, retry once with handwriting-safe settings.
    if (
        not handwriting_safe
        and (result.get("status") == "ok" or result.get("error_type") in {ERR_EMPTY, ERR_TIMEOUT})
        and (not result.get("text", "").strip() or result.get("confidence", 0.0) < 45.0)
    ):
        alt = run_ocr(png_bytes, timeout=timeout, handwriting_safe=True, retries=0)
        if alt.get("status") == "ok" and len(alt.get("text", "")) >= len(result.get("text", "")):
            if alt.get("confidence", 0.0) >= result.get("confidence", 0.0) or not result.get("text", "").strip():
                return alt
    return result


# --- Layer 2: Gemini Multimodal Document Extraction (opt-in only) ---

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("Provider redirects are not permitted")


def _gemini_native_endpoint(base_url: str, model: str) -> str | None:
    """Derive the native Gemini generateContent URL from an OpenAI-compat or native base URL."""
    parts = urlsplit(base_url.rstrip("/"))
    if parts.scheme != "https" or not parts.hostname:
        return None
    if parts.hostname == "generativelanguage.googleapis.com":
        clean_model = model.removeprefix("models/")
        return f"https://{parts.hostname}/v1beta/models/{clean_model}:generateContent"
    return None


def _classify_http_error(code: int, body: str) -> tuple[str, str]:
    lower = body.lower()
    if code in (401, 403):
        return ERR_AUTH, "AI provider authentication failed or access denied."
    if code == 404 or "model" in lower and ("not found" in lower or "not supported" in lower):
        return ERR_INVALID_MODEL, "Configured AI model is invalid or unavailable."
    if code == 429 or "quota" in lower or "resource_exhausted" in lower:
        return ERR_QUOTA, "AI provider rate limit or quota exhausted."
    return ERR_PROVIDER, f"AI provider returned HTTP {code}."


EXTRACTION_PROMPT = (
    "You are a precise document transcription engine. Extract ALL visible content from the provided "
    "document page(s) accurately without inventing or guessing missing information.\n"
    "Rules:\n"
    "- Preserve headings and section structure using Markdown.\n"
    "- Transcribe handwritten and printed text faithfully.\n"
    "- Extract mathematical expressions in LaTeX notation ($...$ or $$...$$).\n"
    "- Extract tables as Markdown tables.\n"
    "- Briefly describe any diagrams, flowcharts, or figures as [Diagram: ...].\n"
    "- Mark genuinely illegible words or symbols as [illegible].\n"
    "- Return ONLY a JSON array of objects, one per page requested, with keys:\n"
    '  {"page": <integer page number>, "heading": <short string>, "text": <full extracted Markdown text>, '
    '"content_type": <"handwritten"|"scanned"|"diagram"|"table"|"mixed">, "uncertainty": <string or empty>}\n'
)


def _get_llm_config() -> tuple[str, str, str] | None:
    key = os.getenv("IKRLS_LLM_API_KEY", "").strip()
    model = os.getenv("IKRLS_LLM_MODEL", "").strip()
    base = os.getenv("IKRLS_LLM_BASE_URL", "").strip().rstrip("/")
    parts = urlsplit(base)
    if key and model and parts.scheme == "https" and parts.hostname and not (parts.username or parts.password or parts.query or parts.fragment):
        return base, model, key
    return None


def gemini_extract_images(
    page_items: list[tuple[int, bytes, str]],
    timeout: int = 45,
) -> dict[str, Any]:
    """Extract text, tables, formulas, and diagram descriptions from page images or PDF bytes.

    Args:
        page_items: list of (page_number, raw_bytes, mime_type). For a native PDF batch,
            pass [(first_page, pdf_bytes, "application/pdf")] and include target page_numbers
            in the prompt via gemini_extract_pdf().
    Returns:
        {"status": "ok"|"error", "pages": [...], "error_type": str|None, "error": str|None}
    """
    config = _get_llm_config()
    if not config:
        return {
            "status": "error",
            "pages": [],
            "error_type": ERR_AUTH,
            "error": "AI provider is not configured for multimodal extraction.",
        }
    base, model, key = config
    page_nums = [p for p, _, _ in page_items]
    prompt = f"{EXTRACTION_PROMPT}\nRequested pages: {page_nums}."

    native_url = _gemini_native_endpoint(base, model)
    try:
        if native_url:
            parts: list[dict[str, Any]] = [{"text": prompt}]
            for page_no, raw, mime in page_items:
                parts.append({"text": f"--- Page {page_no} ---"})
                parts.append({
                    "inline_data": {
                        "mime_type": mime,
                        "data": base64.b64encode(raw).decode("ascii"),
                    }
                })
            body = json.dumps({
                "contents": [{"role": "user", "parts": parts}],
                "generationConfig": {
                    "temperature": 0.1,
                    "maxOutputTokens": 4096,
                    "responseMimeType": "application/json",
                },
            }).encode("utf-8")
            req = urllib.request.Request(
                native_url,
                data=body,
                headers={
                    "x-goog-api-key": key,
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
                method="POST",
            )
        else:
            content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
            for page_no, raw, mime in page_items:
                b64 = base64.b64encode(raw).decode("ascii")
                content.append({"type": "text", "text": f"--- Page {page_no} ---"})
                content.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
            body = json.dumps({
                "model": model,
                "messages": [{"role": "user", "content": content}],
                "temperature": 0.1,
                "max_tokens": 4096,
            }).encode("utf-8")
            req = urllib.request.Request(
                base + "/chat/completions",
                data=body,
                headers={
                    "Authorization": "Bearer " + key,
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
                method="POST",
            )

        with urllib.request.build_opener(_NoRedirect()).open(req, timeout=max(5, timeout)) as resp:
            resp_bytes = resp.read(512 * 1024 + 1)
        if len(resp_bytes) > 512 * 1024:
            return {
                "status": "error",
                "pages": [],
                "error_type": ERR_LIMIT,
                "error": "Multimodal extraction response exceeded size limit.",
            }
        data = json.loads(resp_bytes.decode("utf-8", "replace"))
        if native_url:
            candidates = data.get("candidates") or []
            if not candidates:
                return {
                    "status": "error",
                    "pages": [],
                    "error_type": ERR_EMPTY,
                    "error": "Gemini returned no extraction candidates.",
                }
            text_parts = candidates[0].get("content", {}).get("parts", [])
            raw_text = "".join(p.get("text", "") for p in text_parts if isinstance(p, dict))
        else:
            raw_text = data["choices"][0]["message"]["content"]
    except urllib.error.HTTPError as exc:
        err_body = ""
        try:
            err_body = exc.read(4096).decode("utf-8", "replace")
        except Exception:
            pass
        err_type, msg = _classify_http_error(exc.code, err_body)
        return {"status": "error", "pages": [], "error_type": err_type, "error": msg}
    except TimeoutError:
        return {"status": "error", "pages": [], "error_type": ERR_TIMEOUT, "error": "Multimodal extraction timed out."}
    except Exception as exc:
        log.warning("Multimodal extraction failed (%s)", type(exc).__name__)
        return {"status": "error", "pages": [], "error_type": ERR_PROVIDER, "error": f"Multimodal extraction failed ({type(exc).__name__})."}

    return _parse_extraction_json(raw_text, page_nums)


def gemini_extract_pdf(pdf_bytes: bytes, page_numbers: list[int], timeout: int = 60) -> dict[str, Any]:
    """Send a PDF (or subset PDF) natively to Gemini for multimodal extraction."""
    config = _get_llm_config()
    if not config:
        return {
            "status": "error",
            "pages": [],
            "error_type": ERR_AUTH,
            "error": "AI provider is not configured for multimodal PDF extraction.",
        }
    base, model, key = config
    native_url = _gemini_native_endpoint(base, model)
    if not native_url:
        return {
            "status": "error",
            "pages": [],
            "error_type": ERR_PROVIDER,
            "error": "Native PDF multimodal extraction requires a Gemini endpoint.",
        }
    prompt = (
        f"{EXTRACTION_PROMPT}\n"
        f"Extract ONLY these 1-indexed pages from the attached PDF: {page_numbers}."
    )
    body = json.dumps({
        "contents": [{
            "role": "user",
            "parts": [
                {"text": prompt},
                {
                    "inline_data": {
                        "mime_type": "application/pdf",
                        "data": base64.b64encode(pdf_bytes).decode("ascii"),
                    }
                },
            ],
        }],
        "generationConfig": {
            "temperature": 0.1,
            "maxOutputTokens": 8192,
            "responseMimeType": "application/json",
        },
    }).encode("utf-8")
    req = urllib.request.Request(
        native_url,
        data=body,
        headers={
            "x-goog-api-key": key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.build_opener(_NoRedirect()).open(req, timeout=max(10, timeout)) as resp:
            resp_bytes = resp.read(1024 * 1024 + 1)
        if len(resp_bytes) > 1024 * 1024:
            return {"status": "error", "pages": [], "error_type": ERR_LIMIT, "error": "Multimodal response exceeded limit."}
        data = json.loads(resp_bytes.decode("utf-8", "replace"))
        candidates = data.get("candidates") or []
        if not candidates:
            return {"status": "error", "pages": [], "error_type": ERR_EMPTY, "error": "Gemini returned no extraction candidates."}
        text_parts = candidates[0].get("content", {}).get("parts", [])
        raw_text = "".join(p.get("text", "") for p in text_parts if isinstance(p, dict))
    except urllib.error.HTTPError as exc:
        err_body = ""
        try:
            err_body = exc.read(4096).decode("utf-8", "replace")
        except Exception:
            pass
        err_type, msg = _classify_http_error(exc.code, err_body)
        return {"status": "error", "pages": [], "error_type": err_type, "error": msg}
    except TimeoutError:
        return {"status": "error", "pages": [], "error_type": ERR_TIMEOUT, "error": "Multimodal PDF extraction timed out."}
    except Exception as exc:
        log.warning("Multimodal PDF extraction failed (%s)", type(exc).__name__)
        return {"status": "error", "pages": [], "error_type": ERR_PROVIDER, "error": f"Multimodal PDF extraction failed ({type(exc).__name__})."}
    return _parse_extraction_json(raw_text, page_numbers)


def _parse_extraction_json(raw_text: str, requested_pages: list[int]) -> dict[str, Any]:
    cleaned = (raw_text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.I)
    try:
        parsed = json.loads(cleaned)
    except Exception:
        # Graceful fallback when only a single page was requested and model returned prose.
        if len(requested_pages) == 1 and cleaned:
            return {
                "status": "ok",
                "pages": [{
                    "page": requested_pages[0],
                    "heading": f"Page {requested_pages[0]}",
                    "text": cleaned,
                    "content_type": "handwritten",
                    "extraction_method": "gemini_multimodal",
                    "confidence": 75.0,
                    "uncertainty": "",
                }],
                "error_type": None,
                "error": None,
            }
        return {
            "status": "error",
            "pages": [],
            "error_type": ERR_PROVIDER,
            "error": "Could not parse multimodal extraction response.",
        }
    if isinstance(parsed, dict):
        parsed = parsed.get("pages") or [parsed]
    if not isinstance(parsed, list):
        return {
            "status": "error",
            "pages": [],
            "error_type": ERR_PROVIDER,
            "error": "Unexpected multimodal extraction schema.",
        }
    pages_out: list[dict[str, Any]] = []
    seen = set()
    for idx, item in enumerate(parsed):
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        pno = item.get("page")
        if not isinstance(pno, int) or pno < 1:
            pno = requested_pages[idx] if idx < len(requested_pages) else requested_pages[-1]
        if pno not in requested_pages or pno in seen:
            continue
        seen.add(pno)
        uncertainty = str(item.get("uncertainty") or "").strip()
        ctype = str(item.get("content_type") or "handwritten").strip().lower()
        if ctype not in {"handwritten", "scanned", "diagram", "table", "mixed", "text"}:
            ctype = "handwritten"
        heading = str(item.get("heading") or f"Page {pno}").strip()[:100]
        conf = 60.0 if ("[illegible]" in text.lower() or uncertainty) else 85.0
        pages_out.append({
            "page": pno,
            "heading": heading or f"Page {pno}",
            "text": text,
            "content_type": ctype,
            "extraction_method": "gemini_multimodal",
            "confidence": conf,
            "uncertainty": uncertainty,
        })
    if not pages_out:
        return {
            "status": "error",
            "pages": [],
            "error_type": ERR_EMPTY,
            "error": "Multimodal extraction returned no readable text.",
        }
    return {"status": "ok", "pages": pages_out, "error_type": None, "error": None}
