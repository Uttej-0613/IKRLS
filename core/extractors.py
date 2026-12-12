from __future__ import annotations
import csv
import io
import json
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from typing import Dict, List
from .ocr import run_ocr

SUPPORTED_EXTENSIONS = {
    ".pdf", ".doc", ".docx", ".txt", ".rtf", ".odt",
    ".ppt", ".pptx",
    ".xls", ".xlsx", ".csv",
    ".png", ".jpg", ".jpeg", ".webp", ".tiff", ".bmp",
    ".md", ".html", ".htm", ".json",
}


def sanitize_filename(name: str) -> str:
    base = Path(name or "document").name
    cleaned = re.sub(r"[^A-Za-z0-9._ -]", "_", base).strip()
    return cleaned or "document"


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


def extract_document(name: str, data: bytes) -> Dict:
    ext = Path(name).suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise ValueError(f"Unsupported file type: {ext or 'unknown'}")
    if not data:
        raise ValueError("Uploaded file is empty.")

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
            raise ValueError(f"Invalid or corrupted PDF file: {exc}") from exc
        empty_pages = []
        for idx, page in enumerate(reader.pages, 1):
            txt = clean(page.extract_text() or "")
            if txt:
                segments.append({"page": idx, "section": f"Page {idx}", "content_type": "text", "text": txt})
            else:
                empty_pages.append(idx)
        if not segments:
            raise ValueError(
                f"No extractable text found in PDF ({len(reader.pages)} page(s)). "
                "Scanned PDFs require Tesseract/Poppler OCR."
            )
        full_text = "\n".join(s["text"] for s in segments)
        return {"text": full_text, "pages": len(reader.pages), "segments": segments, "type": "PDF"}

    if ext == ".docx":
        from docx import Document
        try:
            doc = Document(io.BytesIO(data))
        except Exception as exc:
            raise ValueError(f"Invalid or corrupted DOCX file: {exc}") from exc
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
            raise ValueError(f"Invalid or corrupted PPTX file: {exc}") from exc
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
            wb = openpyxl.load_workbook(io.BytesIO(data), data_only=False)
        except Exception as exc:
            raise ValueError(f"Invalid or corrupted XLSX file: {exc}") from exc
        for s_idx, sheet_name in enumerate(wb.sheetnames, 1):
            ws = wb[sheet_name]
            rows = []
            for row in ws.iter_rows(values_only=True):
                vals = [str(c) if c is not None else "" for c in row]
                if any(v.strip() for v in vals):
                    rows.append(" | ".join(vals))
            sheet_txt = clean("\n".join(rows))
            if sheet_txt:
                segments.append({"page": s_idx, "section": f"Sheet: {sheet_name}", "content_type": "table", "text": sheet_txt})
        full_text = "\n".join(s["text"] for s in segments)
        return {"text": full_text, "pages": len(wb.sheetnames), "segments": segments, "type": "XLSX"}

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
