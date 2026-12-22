"""Unified, layered document extraction pipeline for IKRLS.

Pipeline:
  file validation & signature check
  -> format detection
  -> native extraction (page/section-level)
  -> quality assessment
  -> local OCR / opt-in Gemini multimodal fallback
  -> normalization & structured representation
"""
from __future__ import annotations

import csv
import io
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable, Dict, List

from .ocr import (
    ERR_AUTH,
    ERR_CORRUPTED,
    ERR_EMPTY,
    ERR_LIMIT,
    ERR_LOW_QUALITY,
    ERR_MISSING_DEP,
    ERR_QUOTA,
    ERR_RENDER,
    ERR_TIMEOUT,
    gemini_extract_images,
    gemini_extract_pdf,
    ocr_pdf_page,
    render_pdf_page,
    run_ocr,
)

log = logging.getLogger(__name__)

CODE_EXTENSIONS = {
    ".py", ".js", ".ts", ".jsx", ".tsx", ".java", ".c", ".cpp", ".h", ".hpp",
    ".cs", ".go", ".rs", ".sql", ".sh", ".css", ".rb", ".php", ".kt", ".swift",
    ".r", ".toml", ".ini", ".cfg",
}

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".tiff", ".bmp"}

ZIP_OFFICE_EXTENSIONS = {".docx", ".pptx", ".xlsx", ".odt", ".ods", ".odp", ".epub"}

SUPPORTED_EXTENSIONS = (
    {
        ".pdf", ".doc", ".docx", ".txt", ".rtf", ".odt", ".ods", ".odp", ".epub",
        ".ppt", ".pptx",
        ".xls", ".xlsx", ".csv", ".tsv",
        ".md", ".html", ".htm", ".json", ".xml", ".yaml", ".yml",
    }
    | IMAGE_EXTENSIONS
    | CODE_EXTENSIONS
)

MIME_BY_EXT = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".tiff": "image/tiff",
    ".bmp": "image/bmp",
}


class ExtractionError(ValueError):
    """Structured extraction error keeping ValueError compatibility."""

    def __init__(
        self,
        message: str,
        *,
        error_type: str = ERR_CORRUPTED,
        retryable: bool = False,
        failed_pages: list[dict[str, Any]] | None = None,
    ):
        super().__init__(message)
        self.error_type = error_type
        self.retryable = retryable
        self.failed_pages = failed_pages or []


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    try:
        return max(minimum, int(os.getenv(name, str(default))))
    except ValueError:
        return default


def get_extraction_limits(public_limits: bool = False) -> dict[str, int]:
    """Return configurable resource-aware safeguards (no arbitrary tiny OCR caps)."""
    if public_limits:
        return {
            "max_pdf_pages": _env_int("IKRLS_GUEST_MAX_PDF_PAGES", 150),
            "max_ocr_pages": _env_int("IKRLS_GUEST_MAX_OCR_PAGES", 150),
            "ocr_deadline_sec": _env_int("IKRLS_GUEST_OCR_DEADLINE_SEC", 600),
            "ocr_page_timeout_sec": _env_int("IKRLS_OCR_PAGE_TIMEOUT_SEC", 25),
            "max_zip_entries": _env_int("IKRLS_GUEST_MAX_ZIP_ENTRIES", 1000),
            "max_zip_total_bytes": _env_int("IKRLS_GUEST_MAX_ZIP_MB", 40) * 1024 * 1024,
            "max_zip_entry_bytes": _env_int("IKRLS_GUEST_MAX_ZIP_ENTRY_MB", 15) * 1024 * 1024,
            "max_xlsx_sheets": _env_int("IKRLS_MAX_XLSX_SHEETS", 30),
            "max_xlsx_rows": _env_int("IKRLS_MAX_XLSX_ROWS", 5000),
            "max_xlsx_cols": _env_int("IKRLS_MAX_XLSX_COLS", 100),
            "max_xlsx_cells": _env_int("IKRLS_MAX_XLSX_CELLS", 100_000),
            "multimodal_batch_size": _env_int("IKRLS_MULTIMODAL_BATCH_SIZE", 4),
            "max_multimodal_pages": _env_int("IKRLS_GUEST_MAX_MULTIMODAL_PAGES", 150),
        }
    return {
        "max_pdf_pages": _env_int("IKRLS_MAX_PDF_PAGES", 500),
        "max_ocr_pages": _env_int("IKRLS_MAX_OCR_PAGES", 100),
        "ocr_deadline_sec": _env_int("IKRLS_OCR_DEADLINE_SEC", 180),
        "ocr_page_timeout_sec": _env_int("IKRLS_OCR_PAGE_TIMEOUT_SEC", 15),
        "max_zip_entries": _env_int("IKRLS_MAX_ZIP_ENTRIES", 2500),
        "max_zip_total_bytes": _env_int("IKRLS_MAX_ZIP_MB", 80) * 1024 * 1024,
        "max_zip_entry_bytes": _env_int("IKRLS_MAX_ZIP_ENTRY_MB", 25) * 1024 * 1024,
        "max_xlsx_sheets": _env_int("IKRLS_MAX_XLSX_SHEETS", 50),
        "max_xlsx_rows": _env_int("IKRLS_MAX_XLSX_ROWS", 10000),
        "max_xlsx_cols": _env_int("IKRLS_MAX_XLSX_COLS", 200),
        "max_xlsx_cells": _env_int("IKRLS_MAX_XLSX_CELLS", 250_000),
        "multimodal_batch_size": _env_int("IKRLS_MULTIMODAL_BATCH_SIZE", 5),
        "max_multimodal_pages": _env_int("IKRLS_MAX_MULTIMODAL_PAGES", 100),
    }


def sanitize_filename(name: str) -> str:
    base = Path((name or "document").replace("\\", "/")).name
    cleaned = re.sub(r"[^A-Za-z0-9._ -]", "_", base).strip()
    return cleaned[:230] if cleaned and cleaned not in {".", ".."} else "document"


def clean(text: str) -> str:
    return " ".join(text.replace("\x00", " ").split())


def clean_preserve_structure(text: str) -> str:
    """Normalize whitespace while preserving Markdown line breaks and tables."""
    text = text.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.split("\n")]
    out: list[str] = []
    blank = 0
    for ln in lines:
        if not ln:
            blank += 1
            if blank <= 1:
                out.append("")
        else:
            blank = 0
            out.append(ln)
    return "\n".join(out).strip()


def assess_text_quality(text: str) -> tuple[bool, float, str]:
    """Assess whether native PDF text is genuinely readable.

    Returns (is_usable, quality_score_0_100, reason).
    """
    stripped = clean(text or "")
    if not stripped:
        return False, 0.0, "empty"
    # Detect unresolved PDF CID font encodings like "(cid:123)"
    cid_hits = len(re.findall(r"\(cid:\d+\)", stripped))
    if cid_hits >= 3 and cid_hits * 8 >= len(stripped) * 0.2:
        return False, 10.0, "garbled_cid_encoding"
    alnum = sum(1 for ch in stripped if ch.isalnum())
    ratio = alnum / max(1, len(stripped))
    if len(stripped) < 12:
        return False, round(ratio * 35, 1), "too_short"
    if ratio < 0.35:
        return False, round(ratio * 50, 1), "low_alnum_ratio"
    # Replacement characters indicate broken decoding
    rep = stripped.count("\ufffd")
    if rep >= 3 and rep / max(1, len(stripped)) > 0.08:
        return False, 20.0, "replacement_chars"
    score = min(100.0, round(60.0 + ratio * 35.0 + min(5.0, len(stripped) / 200.0), 1))
    return True, score, "ok"


def _has_unsafe_xml_declaration(raw: bytes) -> bool:
    head = raw[:4096].lower()
    return b"<!entity" in head


def _validate_signature(ext: str, data: bytes) -> None:
    if ext == ".pdf" and not data.lstrip()[:8].startswith(b"%PDF-"):
        raise ExtractionError("File does not have a valid PDF signature.", error_type=ERR_CORRUPTED)
    if ext in ZIP_OFFICE_EXTENSIONS and not data.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
        raise ExtractionError(f"Invalid or corrupted {ext.upper().lstrip('.')} archive.", error_type=ERR_CORRUPTED)


def _validate_zip_archive(data: bytes, limits: dict[str, int]) -> None:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            if (
                len(entries) > limits["max_zip_entries"]
                or sum(e.file_size for e in entries) > limits["max_zip_total_bytes"]
                or any(e.file_size > limits["max_zip_entry_bytes"] or (e.flag_bits & 1) for e in entries)
            ):
                raise ExtractionError(
                    "Archive exceeds extraction safety limits or is password-protected.",
                    error_type=ERR_LIMIT,
                )
            for e in entries:
                fn = e.filename.replace("\\", "/")
                if fn.startswith("/") or ".." in Path(fn).parts:
                    raise ExtractionError("Archive contains unsafe file paths.", error_type=ERR_CORRUPTED)
    except zipfile.BadZipFile as exc:
        raise ExtractionError("Invalid or corrupted archive file.", error_type=ERR_CORRUPTED) from exc


class _HTMLTextParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts: List[str] = []
        self._skip = False

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self._skip = True

    def handle_endtag(self, tag):
        if tag in {"script", "style"}:
            self._skip = False

    def handle_data(self, data):
        if not self._skip and data.strip():
            self.parts.append(data.strip())


def _convert_via_libreoffice(ext: str, data: bytes, target_ext: str) -> bytes:
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        raise ExtractionError(
            f"Legacy {ext} format requires LibreOffice (soffice) for conversion to {target_ext}, "
            "which is not installed on this system. Convert it to DOCX/PPTX/XLSX and re-upload.",
            error_type=ERR_MISSING_DEP,
        )
    with tempfile.TemporaryDirectory(prefix="ikrls-conv-") as tmp:
        src = Path(tmp) / f"input{ext}"
        src.write_bytes(data)
        try:
            subprocess.run(
                [soffice, "--headless", "--convert-to", target_ext.lstrip("."), "--outdir", tmp, str(src)],
                check=True,
                capture_output=True,
                timeout=45,
            )
        except subprocess.TimeoutExpired as exc:
            raise ExtractionError(
                f"Conversion from {ext} to {target_ext} timed out.",
                error_type=ERR_TIMEOUT,
                retryable=True,
            ) from exc
        except subprocess.SubprocessError as exc:
            raise ExtractionError(
                f"LibreOffice conversion from {ext} to {target_ext} failed.",
                error_type=ERR_CORRUPTED,
            ) from exc
        out = Path(tmp) / f"input{target_ext}"
        if not out.exists():
            raise ExtractionError(
                f"LibreOffice conversion from {ext} to {target_ext} produced no output.",
                error_type=ERR_CORRUPTED,
            )
        return out.read_bytes()


def _extract_pdf(
    name: str,
    data: bytes,
    limits: dict[str, int],
    *,
    allow_external_ai: bool = False,
    content_hash: str = "",
    cache_get: Callable[[str, int], dict[str, Any] | None] | None = None,
    cache_set: Callable[[str, int, dict[str, Any]], None] | None = None,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
) -> Dict[str, Any]:
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(data))
    except Exception as exc:
        raise ExtractionError("Invalid or corrupted PDF file.", error_type=ERR_CORRUPTED) from exc
    if reader.is_encrypted:
        raise ExtractionError(
            "Encrypted PDFs are not supported. Upload an unlocked copy.",
            error_type=ERR_CORRUPTED,
        )
    page_count = len(reader.pages)
    if page_count == 0:
        raise ExtractionError("PDF contains zero pages.", error_type=ERR_EMPTY)
    if page_count > limits["max_pdf_pages"]:
        raise ExtractionError(
            f"PDF has {page_count} pages, exceeding the configured limit of {limits['max_pdf_pages']} pages.",
            error_type=ERR_LIMIT,
        )

    segments_by_page: dict[int, list[dict[str, Any]]] = {}
    warnings: list[str] = []
    failed_pages: list[dict[str, Any]] = []
    visual_pages: list[int] = []
    methods_used: set[str] = set()

    # Phase A: Native text extraction + quality assessment
    for idx, page in enumerate(reader.pages, 1):
        try:
            raw_txt = page.extract_text() or ""
        except Exception:
            raw_txt = ""
        usable, quality, q_reason = assess_text_quality(raw_txt)
        if usable:
            txt = clean_preserve_structure(raw_txt)
            segments_by_page[idx] = [{
                "page": idx,
                "section": f"Page {idx}",
                "heading": f"Page {idx}",
                "content_type": "text",
                "extraction_method": "native",
                "confidence": quality,
                "text": txt,
            }]
            methods_used.add("native")
        else:
            # Check per-workspace extraction cache before spending OCR/multimodal budget
            cached = cache_get(content_hash, idx) if (cache_get and content_hash) else None
            if cached and cached.get("text"):
                segments_by_page[idx] = [cached]
                methods_used.add(cached.get("extraction_method", "cache"))
            else:
                visual_pages.append(idx)
                if q_reason not in {"empty", "too_short"}:
                    warnings.append(f"Page {idx}: native text layer unusable ({q_reason}); attempting visual extraction.")

    if progress_cb:
        progress_cb({
            "stage": "native_done",
            "total_pages": page_count,
            "native_pages": len(segments_by_page),
            "visual_pages": len(visual_pages),
        })

    # Phase B: Visual extraction for image-only / low-quality pages
    if visual_pages:
        deadline = time.monotonic() + limits["ocr_deadline_sec"]
        remaining_visual: list[int] = []
        # Reserve time for local OCR if the remote provider is slow or quota-limited.
        remote_deadline = min(deadline, time.monotonic() + limits["ocr_deadline_sec"] * .65)
        provider_ready = allow_external_ai and bool(os.getenv("IKRLS_LLM_API_KEY", "").strip() and os.getenv("IKRLS_LLM_MODEL", "").strip())

        # B1: Try Gemini multimodal extraction FIRST when user consented and provider is configured.
        if provider_ready:
            batch_size = max(1, limits["multimodal_batch_size"])
            mm_cap = limits["max_multimodal_pages"]
            to_process = visual_pages[:mm_cap]
            if len(visual_pages) > mm_cap:
                for p in visual_pages[mm_cap:]:
                    failed_pages.append({
                        "page": p,
                        "error_type": ERR_LIMIT,
                        "reason": f"Exceeded multimodal page limit ({mm_cap}).",
                        "retryable": True,
                    })

            # Native PDF multimodal batch if PDF is compact (<= 15 MB) and pypdf can subset pages cleanly
            mm_failed_pages: list[int] = []
            if len(data) <= 15 * 1024 * 1024 and "generativelanguage.googleapis.com" in os.getenv("IKRLS_LLM_BASE_URL", ""):
                from pypdf import PdfWriter
                for start in range(0, len(to_process), batch_size):
                    if time.monotonic() >= remote_deadline:
                        mm_failed_pages.extend(to_process[start:])
                        warnings.append("Multimodal extraction deadline reached; remaining pages queued for fallback/retry.")
                        break
                    batch = to_process[start:start + batch_size]
                    if progress_cb:
                        progress_cb({"stage": "multimodal", "page": batch[0], "total_pages": page_count, "indexed_pages": len(segments_by_page)})
                    try:
                        writer = PdfWriter()
                        for p in batch:
                            writer.add_page(reader.pages[p - 1])
                        sub_buf = io.BytesIO()
                        writer.write(sub_buf)
                        local_nums = list(range(1, len(batch) + 1))
                        res = gemini_extract_pdf(
                            sub_buf.getvalue(),
                            local_nums,
                            timeout=max(15, min(60, int(remote_deadline - time.monotonic()))),
                        )
                        if res["status"] == "ok":
                            got_pages: set[int] = set()
                            for item in res["pages"]:
                                local_idx = item["page"] - 1
                                if not 0 <= local_idx < len(batch):
                                    continue
                                orig_page = batch[local_idx]
                                seg = {
                                    "page": orig_page,
                                    "section": item.get("heading") or f"Page {orig_page}",
                                    "heading": item.get("heading") or f"Page {orig_page}",
                                    "content_type": item.get("content_type", "handwritten"),
                                    "extraction_method": "gemini_multimodal",
                                    "confidence": float(item.get("confidence", 80.0)),
                                    "text": clean_preserve_structure(item["text"]),
                                    "uncertainty": item.get("uncertainty", ""),
                                }
                                segments_by_page[orig_page] = [seg]
                                got_pages.add(orig_page)
                                methods_used.add("gemini_multimodal")
                                if cache_set and content_hash:
                                    cache_set(content_hash, orig_page, seg)
                            for p in batch:
                                if p not in got_pages:
                                    mm_failed_pages.append(p)
                        else:
                            err_type = res.get("error_type") or ERR_RENDER
                            warnings.append(f"Multimodal batch (pages {batch[0]}–{batch[-1]}): {res.get('error')}")
                            if err_type in {ERR_AUTH, ERR_QUOTA, "invalid_model"}:
                                mm_failed_pages.extend(to_process[start:])
                                break
                            mm_failed_pages.extend(batch)
                    except Exception as exc:
                        warnings.append(f"Multimodal batch failed ({type(exc).__name__}).")
                        mm_failed_pages.extend(batch)
            else:
                # Image-based multimodal fallback using temp PDF file
                with tempfile.NamedTemporaryFile(suffix=".pdf", prefix="ikrls-pdf-", delete=False) as tf:
                    tf.write(data)
                    pdf_path = Path(tf.name)
                try:
                    for start in range(0, len(to_process), batch_size):
                        if time.monotonic() >= remote_deadline:
                            mm_failed_pages.extend(to_process[start:])
                            break
                        batch = to_process[start:start + batch_size]
                        page_items: list[tuple[int, bytes, str]] = []
                        for p in batch:
                            png, err = render_pdf_page(None, p, timeout=limits["ocr_page_timeout_sec"], scale_to=1600, pdf_path=pdf_path)
                            if png:
                                page_items.append((p, png, "image/png"))
                            else:
                                mm_failed_pages.append(p)
                                if err:
                                    warnings.append(f"Page {p}: {err.get('error')}")
                        if not page_items:
                            continue
                        res = gemini_extract_images(page_items, timeout=max(15, min(60, int(remote_deadline - time.monotonic()))))
                        if res["status"] == "ok":
                            got_pages = set()
                            for item in res["pages"]:
                                orig_page = item["page"]
                                seg = {
                                    "page": orig_page,
                                    "section": item.get("heading") or f"Page {orig_page}",
                                    "heading": item.get("heading") or f"Page {orig_page}",
                                    "content_type": item.get("content_type", "handwritten"),
                                    "extraction_method": "gemini_multimodal",
                                    "confidence": float(item.get("confidence", 80.0)),
                                    "text": clean_preserve_structure(item["text"]),
                                    "uncertainty": item.get("uncertainty", ""),
                                }
                                segments_by_page[orig_page] = [seg]
                                got_pages.add(orig_page)
                                methods_used.add("gemini_multimodal")
                                if cache_set and content_hash:
                                    cache_set(content_hash, orig_page, seg)
                            for p, _, _ in page_items:
                                if p not in got_pages:
                                    mm_failed_pages.append(p)
                        else:
                            warnings.append(f"Multimodal image batch: {res.get('error')}")
                            mm_failed_pages.extend([p for p, _, _ in page_items])
                            if res.get("error_type") in {ERR_AUTH, ERR_QUOTA, "invalid_model"}:
                                mm_failed_pages.extend(to_process[start + batch_size:])
                                break
                finally:
                    pdf_path.unlink(missing_ok=True)
            remaining_visual = [p for p in visual_pages if p not in segments_by_page]
        else:
            remaining_visual = visual_pages

        # B2: Local Tesseract OCR fallback for any pages still needing extraction
        if remaining_visual:
            ocr_cap = limits["max_ocr_pages"]
            ocr_done = 0
            pdf_path: Path | None = None
            try:
                with tempfile.NamedTemporaryFile(suffix=".pdf", prefix="ikrls-pdf-", delete=False) as tf:
                    tf.write(data)
                    pdf_path = Path(tf.name)
                missing_dep_seen = False
                for p in remaining_visual:
                    if missing_dep_seen:
                        failed_pages.append({
                            "page": p,
                            "error_type": ERR_MISSING_DEP,
                            "reason": "OCR dependencies (Tesseract/Poppler) are not installed.",
                            "retryable": True,
                        })
                        continue
                    if ocr_done >= ocr_cap:
                        failed_pages.append({
                            "page": p,
                            "error_type": ERR_LIMIT,
                            "reason": f"OCR page limit reached ({ocr_cap} pages).",
                            "retryable": True,
                        })
                        warnings.append(f"Page {p}: OCR page limit ({ocr_cap}) reached.")
                        continue
                    left = deadline - time.monotonic()
                    if left <= 1:
                        failed_pages.append({
                            "page": p,
                            "error_type": ERR_TIMEOUT,
                            "reason": "OCR processing deadline reached.",
                            "retryable": True,
                        })
                        warnings.append(f"Page {p}: OCR processing deadline reached.")
                        continue
                    if progress_cb:
                        progress_cb({"stage": "ocr", "page": p, "total_pages": page_count, "indexed_pages": len(segments_by_page)})
                    ocr_done += 1
                    per_page_timeout = max(2, min(limits["ocr_page_timeout_sec"], int(left)))
                    res = ocr_pdf_page(data, p, timeout=per_page_timeout, pdf_path=pdf_path)
                    if res.get("status") == "ok" and res.get("text", "").strip():
                        txt = clean(res["text"])
                        conf = float(res.get("confidence", 0.0))
                        method = res.get("extraction_method", "tesseract")
                        seg = {
                            "page": p,
                            "section": f"Page {p}",
                            "heading": f"Page {p}",
                            "content_type": "ocr",
                            "extraction_method": method,
                            "confidence": conf,
                            "text": txt,
                        }
                        segments_by_page[p] = [seg]
                        methods_used.add(method)
                        if cache_set and content_hash:
                            cache_set(content_hash, p, seg)
                        if conf < 60:
                            warnings.append(f"Page {p}: low OCR confidence ({conf:.0f}%); enable AI multimodal extraction for handwritten notes.")
                    else:
                        etype = res.get("error_type") or ERR_EMPTY
                        msg = res.get("error") or "OCR found no readable text."
                        if etype == ERR_MISSING_DEP:
                            missing_dep_seen = True
                        failed_pages.append({
                            "page": p,
                            "error_type": etype,
                            "reason": msg,
                            "retryable": etype in {ERR_TIMEOUT, ERR_MISSING_DEP, ERR_QUOTA},
                        })
                        warnings.append(f"Page {p}: no readable text. {msg}")
            finally:
                if pdf_path is not None:
                    pdf_path.unlink(missing_ok=True)

    segments: list[dict[str, Any]] = []
    for p in sorted(segments_by_page):
        segments.extend(segments_by_page[p])

    if not segments:
        first_fail = failed_pages[0] if failed_pages else None
        primary_type = first_fail["error_type"] if first_fail else ERR_EMPTY
        hint = ""
        if not allow_external_ai and visual_pages:
            hint = " This appears to be a scanned or handwritten PDF. Enable External AI consent to extract handwritten notes with Gemini multimodal vision."
        msg = f"No readable PDF text was extracted ({page_count} page(s), {len(failed_pages)} failed). "
        if first_fail:
            msg += f"Page {first_fail['page']}: {first_fail['reason']}"
        else:
            msg += "The PDF is empty."
        raise ExtractionError(msg + hint, error_type=primary_type, retryable=True, failed_pages=failed_pages)

    indexed_pages = len(segments_by_page)
    status = "partial" if failed_pages else "ok"
    return {
        "text": "\n".join(s["text"] for s in segments),
        "pages": page_count,
        "indexed_pages": indexed_pages,
        "failed_pages": failed_pages,
        "status": status,
        "extraction_method": "+".join(sorted(methods_used)) or "native",
        "segments": segments,
        "type": "PDF",
        "warnings": warnings,
    }


def extract_document(
    name: str,
    data: bytes,
    public_limits: bool = False,
    *,
    allow_external_ai: bool = False,
    content_hash: str = "",
    cache_get: Callable[[str, int], dict[str, Any] | None] | None = None,
    cache_set: Callable[[str, int, dict[str, Any]], None] | None = None,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
) -> Dict[str, Any]:
    """Extract structured content and metadata from a supported document."""
    ext = Path(name).suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise ExtractionError(f"Unsupported file type: {ext or 'unknown'}", error_type="unsupported_format")
    if not data:
        raise ExtractionError("Uploaded file is empty.", error_type=ERR_EMPTY)

    limits = get_extraction_limits(public_limits=public_limits)
    _validate_signature(ext, data)

    if ext in ZIP_OFFICE_EXTENSIONS:
        _validate_zip_archive(data, limits)

    # Legacy Office formats via LibreOffice conversion when available
    if ext == ".doc":
        data = _convert_via_libreoffice(".doc", data, ".docx")
        ext = ".docx"
    elif ext == ".ppt":
        data = _convert_via_libreoffice(".ppt", data, ".pptx")
        ext = ".pptx"
    elif ext == ".xls":
        data = _convert_via_libreoffice(".xls", data, ".xlsx")
        ext = ".xlsx"

    segments: List[Dict[str, Any]] = []

    if ext == ".pdf":
        return _extract_pdf(
            name,
            data,
            limits,
            allow_external_ai=allow_external_ai,
            content_hash=content_hash,
            cache_get=cache_get,
            cache_set=cache_set,
            progress_cb=progress_cb,
        )

    if ext == ".docx":
        from docx import Document
        try:
            doc = Document(io.BytesIO(data))
        except Exception as exc:
            raise ExtractionError("Invalid or corrupted DOCX file.", error_type=ERR_CORRUPTED) from exc
        current_section = "Document Body"
        buf: List[str] = []
        for p in doc.paragraphs:
            t = p.text.strip()
            if not t:
                continue
            if p.style and p.style.name.startswith("Heading"):
                if buf:
                    segments.append({
                        "page": 1, "section": current_section, "heading": current_section,
                        "content_type": "text", "extraction_method": "native", "confidence": 100.0,
                        "text": clean(" ".join(buf)),
                    })
                    buf = []
                current_section = t[:80]
                buf.append(t)
            else:
                buf.append(t)
        if buf:
            segments.append({
                "page": 1, "section": current_section, "heading": current_section,
                "content_type": "text", "extraction_method": "native", "confidence": 100.0,
                "text": clean(" ".join(buf)),
            })
        for t_idx, table in enumerate(doc.tables, 1):
            rows = [" | ".join(cell.text.strip() for cell in row.cells) for row in table.rows]
            tbl_txt = clean_preserve_structure("\n".join(rows))
            if tbl_txt:
                segments.append({
                    "page": 1, "section": f"Table {t_idx}", "heading": f"Table {t_idx}",
                    "content_type": "table", "extraction_method": "native", "confidence": 100.0,
                    "text": tbl_txt,
                })
        full_text = "\n".join(s["text"] for s in segments)
        return {"text": full_text, "pages": 1, "indexed_pages": 1, "failed_pages": [], "status": "ok",
                "extraction_method": "native", "segments": segments, "type": "DOCX", "warnings": []}

    if ext in {".odt", ".ods", ".odp"}:
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                xml_bytes = zf.read("content.xml")
            if _has_unsafe_xml_declaration(xml_bytes):
                raise ExtractionError("Unsafe XML entity declaration rejected.", error_type=ERR_CORRUPTED)
            root = ET.fromstring(xml_bytes)
            txt = clean(" ".join(t.strip() for t in root.itertext() if t.strip()))
        except ExtractionError:
            raise
        except Exception as exc:
            raise ExtractionError(f"Invalid or corrupted {ext.upper().lstrip('.')} file: {exc}", error_type=ERR_CORRUPTED) from exc
        label = ext.lstrip(".").upper()
        if txt:
            segments.append({
                "page": 1, "section": f"{label} Document", "heading": f"{label} Document",
                "content_type": "table" if ext == ".ods" else "text",
                "extraction_method": "native", "confidence": 100.0, "text": txt,
            })
        return {"text": txt, "pages": 1, "indexed_pages": 1, "failed_pages": [], "status": "ok",
                "extraction_method": "native", "segments": segments, "type": label, "warnings": []}

    if ext == ".epub":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                html_names = sorted(
                    n for n in zf.namelist()
                    if n.lower().endswith((".xhtml", ".html", ".htm"))
                )
                for idx, hname in enumerate(html_names, 1):
                    raw_html = zf.read(hname).decode("utf-8", errors="ignore")
                    parser = _HTMLTextParser()
                    parser.feed(raw_html)
                    txt = clean(" ".join(parser.parts))
                    if txt:
                        chapter = Path(hname).stem[:80]
                        segments.append({
                            "page": idx, "section": f"Chapter: {chapter}", "heading": chapter,
                            "content_type": "text", "extraction_method": "native", "confidence": 100.0,
                            "text": txt,
                        })
        except Exception as exc:
            raise ExtractionError(f"Invalid or corrupted EPUB file: {exc}", error_type=ERR_CORRUPTED) from exc
        full_text = "\n".join(s["text"] for s in segments)
        return {"text": full_text, "pages": max(1, len(segments)), "indexed_pages": len(segments),
                "failed_pages": [], "status": "ok", "extraction_method": "native",
                "segments": segments, "type": "EPUB", "warnings": []}

    if ext == ".rtf":
        raw = data.decode("utf-8", errors="ignore")
        stripped = re.sub(r"\\[a-zA-Z]+\d* ?|[{}]", " ", raw)
        txt = clean(stripped)
        if txt:
            segments.append({
                "page": 1, "section": "RTF Document", "heading": "RTF Document",
                "content_type": "text", "extraction_method": "native", "confidence": 95.0, "text": txt,
            })
        return {"text": txt, "pages": 1, "indexed_pages": 1, "failed_pages": [], "status": "ok",
                "extraction_method": "native", "segments": segments, "type": "RTF", "warnings": []}

    if ext == ".pptx":
        from pptx import Presentation
        try:
            prs = Presentation(io.BytesIO(data))
        except Exception as exc:
            raise ExtractionError("Invalid or corrupted PPTX file.", error_type=ERR_CORRUPTED) from exc
        warnings: list[str] = []
        for idx, slide in enumerate(prs.slides, 1):
            slide_title = f"Slide {idx}"
            if slide.shapes.title and slide.shapes.title.text.strip():
                slide_title = slide.shapes.title.text.strip()[:80]
            slide_parts: List[str] = []
            for shape in slide.shapes:
                if hasattr(shape, "text") and shape.text.strip():
                    slide_parts.append(shape.text.strip())
                if shape.has_table:
                    rows = [" | ".join(cell.text.strip() for cell in row.cells) for row in shape.table.rows]
                    tbl_txt = clean_preserve_structure("\n".join(rows))
                    if tbl_txt:
                        segments.append({
                            "page": idx, "section": slide_title, "heading": slide_title,
                            "content_type": "table", "extraction_method": "native", "confidence": 100.0,
                            "text": tbl_txt,
                        })
                if shape.shape_type == 13:  # PICTURE
                    try:
                        ocr_res = run_ocr(shape.image.blob, timeout=10)
                        if ocr_res["status"] == "ok" and ocr_res["text"].strip():
                            segments.append({
                                "page": idx, "section": slide_title, "heading": slide_title,
                                "content_type": "ocr", "extraction_method": ocr_res.get("extraction_method", "tesseract"),
                                "confidence": float(ocr_res.get("confidence", 0.0)), "text": clean(ocr_res["text"]),
                            })
                    except Exception:
                        pass
            slide_txt = clean("\n".join(slide_parts))
            if slide_txt:
                segments.append({
                    "page": idx, "section": slide_title, "heading": slide_title,
                    "content_type": "text", "extraction_method": "native", "confidence": 100.0,
                    "text": slide_txt,
                })
            if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
                notes = clean(slide.notes_slide.notes_text_frame.text or "")
                if notes:
                    segments.append({
                        "page": idx, "section": f"{slide_title} (Notes)", "heading": f"{slide_title} (Notes)",
                        "content_type": "notes", "extraction_method": "native", "confidence": 100.0,
                        "text": notes,
                    })
        full_text = "\n".join(s["text"] for s in segments)
        return {"text": full_text, "pages": len(prs.slides), "indexed_pages": len(prs.slides),
                "failed_pages": [], "status": "ok", "extraction_method": "native",
                "segments": segments, "type": "PPTX", "warnings": warnings}

    if ext == ".xlsx":
        import openpyxl
        try:
            wb = openpyxl.load_workbook(io.BytesIO(data), data_only=False, read_only=True, keep_links=False)
        except Exception as exc:
            raise ExtractionError("Invalid or corrupted XLSX file.", error_type=ERR_CORRUPTED) from exc
        try:
            if len(wb.sheetnames) > limits["max_xlsx_sheets"]:
                raise ExtractionError(f"Spreadsheet exceeds {limits['max_xlsx_sheets']} sheets.", error_type=ERR_LIMIT)
            total_cells = 0
            for s_idx, sheet_name in enumerate(wb.sheetnames, 1):
                ws = wb[sheet_name]
                if (ws.max_row or 0) > limits["max_xlsx_rows"] or (ws.max_column or 0) > limits["max_xlsx_cols"]:
                    raise ExtractionError("Spreadsheet exceeds row or column limits.", error_type=ERR_LIMIT)
                for row_no, row in enumerate(ws.iter_rows(values_only=True), 1):
                    total_cells += len(row)
                    if row_no > limits["max_xlsx_rows"] or len(row) > limits["max_xlsx_cols"] or total_cells > limits["max_xlsx_cells"]:
                        raise ExtractionError("Spreadsheet exceeds extraction limits.", error_type=ERR_LIMIT)
                    vals = [str(c)[:1000] if c is not None else "" for c in row]
                    if any(v.strip() for v in vals):
                        segments.append({
                            "page": s_idx,
                            "section": f"Sheet: {sheet_name} · Row {row_no}",
                            "heading": f"Sheet: {sheet_name}",
                            "content_type": "table",
                            "extraction_method": "native",
                            "confidence": 100.0,
                            "text": " | ".join(vals),
                        })
            return {"text": "\n".join(s["text"] for s in segments), "pages": len(wb.sheetnames),
                    "indexed_pages": len(wb.sheetnames), "failed_pages": [], "status": "ok",
                    "extraction_method": "native", "segments": segments, "type": "XLSX", "warnings": []}
        finally:
            wb.close()

    if ext in {".csv", ".tsv"}:
        delim = "\t" if ext == ".tsv" else ","
        raw = data.decode("utf-8", errors="ignore")
        reader = csv.reader(io.StringIO(raw), delimiter=delim)
        rows = [" | ".join(r) for r in reader if any(c.strip() for c in r)]
        txt = clean_preserve_structure("\n".join(rows))
        label = ext.lstrip(".").upper()
        if txt:
            segments.append({
                "page": 1, "section": f"{label} Table", "heading": f"{label} Table",
                "content_type": "table", "extraction_method": "native", "confidence": 100.0, "text": txt,
            })
        return {"text": txt, "pages": 1, "indexed_pages": 1, "failed_pages": [], "status": "ok",
                "extraction_method": "native", "segments": segments, "type": label, "warnings": []}

    if ext in {".txt", ".md"}:
        raw_txt = data.decode("utf-8", errors="ignore")
        txt = clean_preserve_structure(raw_txt)
        if ext == ".md" and txt:
            # Heading-aware Markdown segmentation
            current_heading = "Markdown"
            buf_lines: list[str] = []
            for ln in txt.split("\n"):
                if re.match(r"^#{1,6}\s+", ln):
                    if buf_lines:
                        segments.append({
                            "page": 1, "section": current_heading, "heading": current_heading,
                            "content_type": "text", "extraction_method": "native", "confidence": 100.0,
                            "text": "\n".join(buf_lines).strip(),
                        })
                        buf_lines = []
                    current_heading = re.sub(r"^#{1,6}\s+", "", ln).strip()[:80]
                    buf_lines.append(ln)
                else:
                    buf_lines.append(ln)
            if buf_lines:
                body = "\n".join(buf_lines).strip()
                if body:
                    segments.append({
                        "page": 1, "section": current_heading, "heading": current_heading,
                        "content_type": "text", "extraction_method": "native", "confidence": 100.0,
                        "text": body,
                    })
        elif txt:
            segments.append({
                "page": 1, "section": "Text", "heading": "Text",
                "content_type": "text", "extraction_method": "native", "confidence": 100.0, "text": txt,
            })
        return {"text": txt, "pages": 1, "indexed_pages": 1, "failed_pages": [], "status": "ok",
                "extraction_method": "native", "segments": segments, "type": ext.lstrip(".").upper(), "warnings": []}

    if ext in {".html", ".htm"}:
        parser = _HTMLTextParser()
        parser.feed(data.decode("utf-8", errors="ignore"))
        txt = clean(" ".join(parser.parts))
        if txt:
            segments.append({
                "page": 1, "section": "HTML Document", "heading": "HTML Document",
                "content_type": "text", "extraction_method": "native", "confidence": 100.0, "text": txt,
            })
        return {"text": txt, "pages": 1, "indexed_pages": 1, "failed_pages": [], "status": "ok",
                "extraction_method": "native", "segments": segments, "type": "HTML", "warnings": []}

    if ext == ".json":
        try:
            obj = json.loads(data.decode("utf-8", errors="ignore"))
            txt = clean(json.dumps(obj, ensure_ascii=False))
        except Exception as exc:
            raise ExtractionError(f"Invalid JSON file: {exc}", error_type=ERR_CORRUPTED) from exc
        if txt:
            segments.append({
                "page": 1, "section": "JSON Data", "heading": "JSON Data",
                "content_type": "code", "extraction_method": "native", "confidence": 100.0, "text": txt,
            })
        return {"text": txt, "pages": 1, "indexed_pages": 1, "failed_pages": [], "status": "ok",
                "extraction_method": "native", "segments": segments, "type": "JSON", "warnings": []}

    if ext == ".xml":
        if _has_unsafe_xml_declaration(data):
            raise ExtractionError("Unsafe XML entity declaration rejected.", error_type=ERR_CORRUPTED)
        try:
            root = ET.fromstring(data.decode("utf-8", errors="ignore"))
            parts = [t.strip() for t in root.itertext() if t.strip()]
            txt = clean(" ".join(parts))
        except Exception as exc:
            raise ExtractionError(f"Invalid XML file: {exc}", error_type=ERR_CORRUPTED) from exc
        if txt:
            segments.append({
                "page": 1, "section": "XML Document", "heading": "XML Document",
                "content_type": "code", "extraction_method": "native", "confidence": 100.0, "text": txt,
            })
        return {"text": txt, "pages": 1, "indexed_pages": 1, "failed_pages": [], "status": "ok",
                "extraction_method": "native", "segments": segments, "type": "XML", "warnings": []}

    if ext in {".yaml", ".yml"}:
        txt = clean_preserve_structure(data.decode("utf-8", errors="ignore"))
        if txt:
            segments.append({
                "page": 1, "section": "YAML Config", "heading": "YAML Config",
                "content_type": "code", "extraction_method": "native", "confidence": 100.0, "text": txt,
            })
        return {"text": txt, "pages": 1, "indexed_pages": 1, "failed_pages": [], "status": "ok",
                "extraction_method": "native", "segments": segments, "type": "YAML", "warnings": []}

    if ext in CODE_EXTENSIONS:
        txt = clean_preserve_structure(data.decode("utf-8", errors="ignore"))
        label = ext.lstrip(".").upper()
        if txt:
            segments.append({
                "page": 1, "section": f"{label} Source", "heading": name,
                "content_type": "code", "extraction_method": "native", "confidence": 100.0, "text": txt,
            })
        return {"text": txt, "pages": 1, "indexed_pages": 1, "failed_pages": [], "status": "ok",
                "extraction_method": "native", "segments": segments, "type": f"CODE/{label}", "warnings": []}

    if ext in IMAGE_EXTENSIONS:
        provider_ready = allow_external_ai and bool(os.getenv("IKRLS_LLM_API_KEY", "").strip() and os.getenv("IKRLS_LLM_MODEL", "").strip())
        mime = MIME_BY_EXT.get(ext, "image/png")
        if provider_ready:
            mm_res = gemini_extract_images([(1, data, mime)], timeout=45)
            if mm_res["status"] == "ok" and mm_res["pages"]:
                item = mm_res["pages"][0]
                txt = clean_preserve_structure(item["text"])
                segments.append({
                    "page": 1,
                    "section": item.get("heading") or "Image (Gemini)",
                    "heading": item.get("heading") or "Image",
                    "content_type": item.get("content_type", "handwritten"),
                    "extraction_method": "gemini_multimodal",
                    "confidence": float(item.get("confidence", 85.0)),
                    "text": txt,
                })
                return {"text": txt, "pages": 1, "indexed_pages": 1, "failed_pages": [], "status": "ok",
                        "extraction_method": "gemini_multimodal", "segments": segments,
                        "type": "IMAGE/AI", "warnings": []}

        ocr_res = run_ocr(data, timeout=limits["ocr_page_timeout_sec"])
        if ocr_res["status"] == "ok" and (not ocr_res["text"].strip() or ocr_res["confidence"] < 45):
            alt = run_ocr(data, timeout=limits["ocr_page_timeout_sec"], handwriting_safe=True, retries=0)
            if alt["status"] == "ok" and len(alt["text"]) >= len(ocr_res["text"]):
                ocr_res = alt
        if ocr_res["status"] != "ok":
            raise ExtractionError(
                ocr_res.get("error") or "OCR failed.",
                error_type=ocr_res.get("error_type") or ERR_RENDER,
                retryable=ocr_res.get("error_type") in {ERR_TIMEOUT, ERR_MISSING_DEP},
            )
        txt = clean(ocr_res["text"])
        if txt:
            segments.append({
                "page": 1,
                "section": f"OCR (conf {ocr_res['confidence']}%)",
                "heading": "OCR Image",
                "content_type": "ocr",
                "extraction_method": ocr_res.get("extraction_method", "tesseract"),
                "confidence": float(ocr_res.get("confidence", 0.0)),
                "text": txt,
            })
        return {"text": txt, "pages": 1, "indexed_pages": 1, "failed_pages": [], "status": "ok",
                "extraction_method": ocr_res.get("extraction_method", "tesseract"),
                "segments": segments, "type": "IMAGE/OCR", "warnings": []}

    raise ExtractionError(f"Unsupported file type: {ext}", error_type="unsupported_format")
