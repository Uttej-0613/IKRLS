from __future__ import annotations
import csv
import io
import json
import re
import shutil
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from typing import Dict, List
from .ocr import run_ocr, ocr_pdf_page

SUPPORTED_EXTENSIONS = {
    ".pdf", ".doc", ".docx", ".txt", ".rtf", ".odt",
    ".ppt", ".pptx",
    ".xls", ".xlsx", ".csv",
    ".png", ".jpg", ".jpeg", ".webp", ".tiff", ".bmp",
    ".md", ".html", ".htm", ".json",
}


def sanitize_filename(name: str) -> str:
    base = Path((name or "document").replace("\\", "/")).name
    cleaned = re.sub(r"[^A-Za-z0-9._ -]", "_", base).strip()
    return cleaned[:230] if cleaned and cleaned not in {".", ".."} else "document"


def clean(text: str) -> str:
    return " ".join(text.replace("\x00", " ").split())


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
        raise ValueError(
            f"Legacy {ext} format requires LibreOffice (soffice) for conversion to {target_ext}, "
            "which is not installed on this system."
        )
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / f"input{ext}"
        src.write_bytes(data)
        subprocess.run(
            [soffice, "--headless", "--convert-to", target_ext.lstrip("."), "--outdir", tmp, str(src)],
            check=True,
            capture_output=True,
            timeout=30,
        )
        out = Path(tmp) / f"input{target_ext}"
        if not out.exists():
            raise ValueError(f"LibreOffice conversion from {ext} to {target_ext} failed.")
        return out.read_bytes()


def extract_document(name: str, data: bytes, public_limits=False) -> Dict:
    ext = Path(name).suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise ValueError(f"Unsupported file type: {ext or 'unknown'}")
    if not data:
        raise ValueError("Uploaded file is empty.")

    if ext in {".docx", ".pptx", ".xlsx", ".odt"}:
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                entries = archive.infolist()
                if (len(entries) > 1500 or sum(e.file_size for e in entries) > 50 * 1024 * 1024
                    or any(e.file_size > 20 * 1024 * 1024 or e.flag_bits & 1 for e in entries)):
                    raise ValueError("Office document exceeds extraction limits.")
        except zipfile.BadZipFile as exc:
            raise ValueError("Invalid or corrupted Office file.") from exc

    if public_limits and ext in {".doc", ".ppt", ".xls"}:
        raise ValueError("Convert legacy Office files to DOCX, PPTX or XLSX first.")

    # Legacy Office formats via LibreOffice conversion
    if ext == ".doc":
        data = _convert_via_libreoffice(".doc", data, ".docx")
        ext = ".docx"
    elif ext == ".ppt":
        data = _convert_via_libreoffice(".ppt", data, ".pptx")
        ext = ".pptx"
    elif ext == ".xls":
        data = _convert_via_libreoffice(".xls", data, ".xlsx")
        ext = ".xlsx"

    segments: List[Dict] = []

    if ext == ".pdf":
        from pypdf import PdfReader
        try:
            reader = PdfReader(io.BytesIO(data))
        except Exception as exc:
            raise ValueError("Invalid or corrupted PDF file.") from exc
        if reader.is_encrypted:
            raise ValueError("Encrypted PDFs are not supported. Upload an unlocked copy.")
        page_count = len(reader.pages)
        if page_count > (50 if public_limits else 300):
            raise ValueError("PDF exceeds the page limit.")
        warnings = []
        ocr_count = 0
        deadline = time.monotonic() + (30 if public_limits else 90)
        for idx, page in enumerate(reader.pages, 1):
            try:
                txt = clean(page.extract_text() or "")
            except Exception:
                txt = ""
            if txt:
                segments.append({"page": idx, "section": f"Page {idx}", "content_type": "text", "text": txt})
                continue
            if ocr_count >= (4 if public_limits else 12) or time.monotonic() >= deadline:
                warnings.append(f"Page {idx}: no text; OCR processing limit reached.")
                continue
            ocr_count += 1
            result = ocr_pdf_page(data, idx, timeout=max(1, min(6, int((deadline - time.monotonic()) / 2))))
            if result.get("status") == "ok" and result.get("text", "").strip():
                segments.append({"page": idx, "section": f"Page {idx}", "content_type": "ocr", "text": clean(result["text"])})
                if result.get("confidence", 0) < 60:
                    warnings.append(f"Page {idx}: low OCR confidence; verify against the original.")
            else:
                warnings.append(f"Page {idx}: no readable text. {result.get('error') or 'OCR found no text.'}")
        if not segments:
            raise ValueError("No readable PDF text was extracted. " + (warnings[0] if warnings else "The PDF is empty."))
        return {"text": "\n".join(s["text"] for s in segments), "pages": page_count,
                "segments": segments, "type": "PDF", "warnings": warnings}

    if ext == ".docx":
        from docx import Document
        try:
            doc = Document(io.BytesIO(data))
        except Exception as exc:
            raise ValueError("Invalid or corrupted DOCX file.") from exc
        current_section = "Document Body"
        buf: List[str] = []
        for p in doc.paragraphs:
            t = p.text.strip()
            if not t:
                continue
            if p.style and p.style.name.startswith("Heading"):
                if buf:
                    segments.append({"page": 1, "section": current_section, "content_type": "text", "text": clean(" ".join(buf))})
                    buf = []
                current_section = t[:80]
                buf.append(t)
            else:
                buf.append(t)
        if buf:
            segments.append({"page": 1, "section": current_section, "content_type": "text", "text": clean(" ".join(buf))})
        for t_idx, table in enumerate(doc.tables, 1):
            rows = [" | ".join(cell.text.strip() for cell in row.cells) for row in table.rows]
            tbl_txt = clean("\n".join(rows))
            if tbl_txt:
                segments.append({"page": 1, "section": f"Table {t_idx}", "content_type": "table", "text": tbl_txt})
        full_text = "\n".join(s["text"] for s in segments)
        return {"text": full_text, "pages": 1, "segments": segments, "type": "DOCX"}

    if ext == ".odt":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                xml_bytes = zf.read("content.xml")
            root = ET.fromstring(xml_bytes)
            txt = clean(" ".join(t.strip() for t in root.itertext() if t.strip()))
        except Exception as exc:
            raise ValueError(f"Invalid or corrupted ODT file: {exc}") from exc
        if txt:
            segments.append({"page": 1, "section": "ODT Document", "content_type": "text", "text": txt})
        return {"text": txt, "pages": 1, "segments": segments, "type": "ODT"}

    if ext == ".rtf":
        raw = data.decode("utf-8", errors="ignore")
        stripped = re.sub(r"\\[a-zA-Z]+\d* ?|[{}]", " ", raw)
        txt = clean(stripped)
        if txt:
            segments.append({"page": 1, "section": "RTF Document", "content_type": "text", "text": txt})
        return {"text": txt, "pages": 1, "segments": segments, "type": "RTF"}

    if ext == ".pptx":
        from pptx import Presentation
        try:
            prs = Presentation(io.BytesIO(data))
        except Exception as exc:
            raise ValueError("Invalid or corrupted PPTX file.") from exc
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
                    tbl_txt = clean("\n".join(rows))
                    if tbl_txt:
                        segments.append({"page": idx, "section": slide_title, "content_type": "table", "text": tbl_txt})
                if shape.shape_type == 13:  # PICTURE
                    try:
                        ocr_res = run_ocr(shape.image.blob)
                        if ocr_res["status"] == "ok" and ocr_res["text"]:
                            segments.append({"page": idx, "section": slide_title, "content_type": "ocr", "text": ocr_res["text"]})
                    except Exception:
                        pass
            slide_txt = clean("\n".join(slide_parts))
            if slide_txt:
                segments.append({"page": idx, "section": slide_title, "content_type": "text", "text": slide_txt})
            if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
                notes = clean(slide.notes_slide.notes_text_frame.text or "")
                if notes:
                    segments.append({"page": idx, "section": f"{slide_title} (Notes)", "content_type": "notes", "text": notes})
        full_text = "\n".join(s["text"] for s in segments)
        return {"text": full_text, "pages": len(prs.slides), "segments": segments, "type": "PPTX"}

    if ext == ".xlsx":
        import openpyxl
        try:
            wb = openpyxl.load_workbook(io.BytesIO(data), data_only=False, read_only=True, keep_links=False)
        except Exception as exc:
            raise ValueError("Invalid or corrupted XLSX file.") from exc
        try:
            if len(wb.sheetnames) > 30:
                raise ValueError("Spreadsheet exceeds 30 sheets.")
            total_cells = 0
            for s_idx, sheet_name in enumerate(wb.sheetnames, 1):
                ws = wb[sheet_name]
                if (ws.max_row or 0) > 5000 or (ws.max_column or 0) > 100:
                    raise ValueError("Spreadsheet exceeds row or column limits.")
                for row_no, row in enumerate(ws.iter_rows(values_only=True), 1):
                    total_cells += len(row)
                    if row_no > 5000 or len(row) > 100 or total_cells > 100_000:
                        raise ValueError("Spreadsheet exceeds extraction limits.")
                    vals = [str(c)[:1000] if c is not None else "" for c in row]
                    if any(v.strip() for v in vals):
                        segments.append({"page": s_idx, "section": f"Sheet: {sheet_name} · Row {row_no}",
                                         "content_type": "table", "text": " | ".join(vals)})
            return {"text": "\n".join(s["text"] for s in segments), "pages": len(wb.sheetnames),
                    "segments": segments, "type": "XLSX"}
        finally:
            wb.close()

    if ext == ".csv":
        raw = data.decode("utf-8", errors="ignore")
        reader = csv.reader(io.StringIO(raw))
        rows = [" | ".join(r) for r in reader if any(c.strip() for c in r)]
        txt = clean("\n".join(rows))
        if txt:
            segments.append({"page": 1, "section": "CSV Table", "content_type": "table", "text": txt})
        return {"text": txt, "pages": 1, "segments": segments, "type": "CSV"}

    if ext in {".txt", ".md"}:
        txt = clean(data.decode("utf-8", errors="ignore"))
        if txt:
            segments.append({"page": 1, "section": "Markdown" if ext == ".md" else "Text", "content_type": "text", "text": txt})
        return {"text": txt, "pages": 1, "segments": segments, "type": ext.lstrip(".").upper()}

    if ext in {".html", ".htm"}:
        parser = _HTMLTextParser()
        parser.feed(data.decode("utf-8", errors="ignore"))
        txt = clean(" ".join(parser.parts))
        if txt:
            segments.append({"page": 1, "section": "HTML Document", "content_type": "text", "text": txt})
        return {"text": txt, "pages": 1, "segments": segments, "type": "HTML"}

    if ext == ".json":
        try:
            obj = json.loads(data.decode("utf-8", errors="ignore"))
            txt = clean(json.dumps(obj, ensure_ascii=False))
        except Exception as exc:
            raise ValueError(f"Invalid JSON file: {exc}") from exc
        if txt:
            segments.append({"page": 1, "section": "JSON Data", "content_type": "code", "text": txt})
        return {"text": txt, "pages": 1, "segments": segments, "type": "JSON"}

    if ext in {".png", ".jpg", ".jpeg", ".webp", ".tiff", ".bmp"}:
        ocr_res = run_ocr(data)
        if ocr_res["status"] != "ok":
            raise ValueError(ocr_res["error"] or "OCR failed.")
        txt = clean(ocr_res["text"])
        if txt:
            segments.append({"page": 1, "section": f"OCR (conf {ocr_res['confidence']}%)", "content_type": "ocr", "text": txt})
        return {"text": txt, "pages": 1, "segments": segments, "type": "IMAGE/OCR"}

    raise ValueError(f"Unsupported file type: {ext}")
