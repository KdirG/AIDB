import json
import os
import re
from typing import Any, Dict, List, Optional, Tuple
from sqlalchemy import inspect, text

try:
    import fitz  # PyMuPDF
except ImportError:
    fitz = None

try:
    from rapidocr_onnxruntime import RapidOCR
except ImportError:
    RapidOCR = None


_OCR_ENGINE = None



def _get_ocr_engine():
    global _OCR_ENGINE
    if _OCR_ENGINE is None and RapidOCR is not None:
        _OCR_ENGINE = RapidOCR()
    return _OCR_ENGINE



class DocumentLayoutExtractor:
    """
    Duzen ve tablo korumali belge okuma (Layout-Aware OCR) sinifi.
    PDF (metin veya taranmis) ve gorsel (.png, .jpg, .jpeg) belgeleri
    iki sutunlu form ve ic tablo duzenini koruyarak yapilandirilmis Markdown/JSON
    formatina donusturur.
    """

    SUPPORTED_LAYOUT_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg"}

    @classmethod
    def is_visual_or_pdf(cls, filename: str) -> bool:
        if not filename:
            return False
        ext = os.path.splitext(filename.strip())[1].lower()
        return ext in cls.SUPPORTED_LAYOUT_EXTENSIONS

    @staticmethod
    def _table_to_markdown(headers: List[str], rows: List[List[str]]) -> str:
        if not headers and not rows:
            return ""
        cols = headers if headers else [f"Col{i+1}" for i in range(len(rows[0]))]
        safe_cols = [str(c or "").replace("|", "/").replace("\n", " ").strip() for c in cols]
        lines = [
            "| " + " | ".join(safe_cols) + " |",
            "| " + " | ".join(["---"] * len(safe_cols)) + " |",
        ]
        for row in rows:
            padded = list(row) + [""] * max(0, len(safe_cols) - len(row))
            cells = [str(c or "").replace("|", "/").replace("\n", " ").strip() for c in padded[:len(safe_cols)]]
            lines.append("| " + " | ".join(cells) + " |")
        return "\n".join(lines)

    @classmethod
    def _reconstruct_ocr_layout(cls, ocr_items: List[Any]) -> Tuple[str, List[Dict[str, Any]], List[Dict[str, Any]]]:
        """
        RapidOCR (bbox, text, score) ciktisini y-satiri ve x-sutunu koordinatlarina
        gore gruplayarak iki sutunlu formlari ve tablolari korur.
        """
        if not ocr_items:
            return "", [], []

        boxes = []
        heights = []
        max_x = 1.0
        for item in ocr_items:
            if not item or len(item) < 2:
                continue
            bbox, txt = item[0], str(item[1] or "").strip()
            if not txt:
                continue
            xs = [p[0] for p in bbox]
            ys = [p[1] for p in bbox]
            x0, x1 = min(xs), max(xs)
            y0, y1 = min(ys), max(ys)
            h = max(1.0, y1 - y0)
            heights.append(h)
            max_x = max(max_x, x1)
            boxes.append({"x0": x0, "x1": x1, "y0": y0, "y1": y1, "yc": (y0 + y1) / 2.0, "text": txt})

        if not boxes:
            return "", [], []

        heights.sort()
        median_h = heights[len(heights) // 2]
        y_tol = max(10.0, median_h * 0.75)

        boxes.sort(key=lambda b: (b["yc"], b["x0"]))
        visual_rows: List[List[Dict[str, Any]]] = []
        for b in boxes:
            if not visual_rows or abs(b["yc"] - visual_rows[-1][0]["yc"]) > y_tol:
                visual_rows.append([b])
            else:
                visual_rows[-1].append(b)

        for r in visual_rows:
            r.sort(key=lambda b: b["x0"])

        md_lines: List[str] = []
        blocks: List[Dict[str, Any]] = []
        tables: List[Dict[str, Any]] = []

        # Ardisik >= 3 hucreli satirlari tablo olarak grupla; 2 sutunlu bloklari soldan/sagdan ayir
        current_table_rows: List[List[str]] = []

        def _flush_table():
            nonlocal current_table_rows
            if len(current_table_rows) >= 2:
                headers = current_table_rows[0]
                body = current_table_rows[1:]
                tables.append({"headers": headers, "rows": body})
                md_lines.append("")
                md_lines.append(cls._table_to_markdown(headers, body))
                md_lines.append("")
            elif len(current_table_rows) == 1:
                md_lines.append(" | ".join(current_table_rows[0]))
            current_table_rows = []

        for r in visual_rows:
            texts = [cell["text"] for cell in r]
            if len(r) >= 3:
                current_table_rows.append(texts)
            else:
                _flush_table()
                if len(r) == 2 and (r[1]["x0"] - r[0]["x1"]) > max_x * 0.12:
                    line = f"[Sol Sutun] {r[0]['text']}  ||  [Sag Sutun] {r[1]['text']}"
                else:
                    line = " ".join(texts)
                md_lines.append(line)
                blocks.append({"y": round(r[0]["y0"], 1), "text": line})

        _flush_table()
        return "\n".join(md_lines).strip(), tables, blocks

    @classmethod
    def _ocr_image_bytes(cls, image_bytes: bytes) -> Tuple[str, List[Dict[str, Any]], List[Dict[str, Any]]]:
        ocr = _get_ocr_engine()
        if ocr is None:
            raise RuntimeError("RapidOCR kurulu degil (rapidocr-onnxruntime).")
        result, _ = ocr(image_bytes)
        return cls._reconstruct_ocr_layout(result or [])

    @classmethod
    def extract(cls, file_path: str) -> Dict[str, Any]:
        if not file_path or not os.path.isfile(file_path):
            raise FileNotFoundError(f"Belge bulunamadi: {file_path}")

        filename = os.path.basename(file_path)
        ext = os.path.splitext(filename)[1].lower()

        if ext in (".png", ".jpg", ".jpeg"):
            with open(file_path, "rb") as f:
                raw_bytes = f.read()
            md, tables, blocks = cls._ocr_image_bytes(raw_bytes)
            return {
                "filename": filename,
                "format": ext.lstrip("."),
                "page_count": 1,
                "markdown": md,
                "tables": tables,
                "blocks": blocks,
            }

        if ext == ".pdf":
            if fitz is None:
                raise RuntimeError("PyMuPDF kurulu degil (pymupdf).")
            doc = fitz.open(file_path)
            all_md: List[str] = []
            all_tables: List[Dict[str, Any]] = []
            all_blocks: List[Dict[str, Any]] = []
            page_count = len(doc)

            try:
                for page_idx, page in enumerate(doc):
                    page_w = page.rect.width or 595.0
                    page_md_parts: List[str] = [f"## Sayfa {page_idx + 1}"]

                    # 1. Yerlesik PDF tablolarini koruyarak cikar
                    table_bboxes = []
                    try:
                        found_tables = page.find_tables()
                        for tbl in getattr(found_tables, "tables", []) or []:
                            extracted = tbl.extract() or []
                            cleaned = [
                                [str(cell or "").replace("\n", " ").strip() for cell in row]
                                for row in extracted
                                if any(cell is not None and str(cell).strip() for cell in row)
                            ]
                            if cleaned:
                                headers = cleaned[0]
                                rows = cleaned[1:] if len(cleaned) > 1 else []
                                all_tables.append({"page": page_idx + 1, "headers": headers, "rows": rows})
                                page_md_parts.append(cls._table_to_markdown(headers, rows))
                                if getattr(tbl, "bbox", None):
                                    table_bboxes.append(tbl.bbox)
                    except Exception:
                        pass

                    # 2. Metin bloklarini iki sutun duzenini bozmadan sirala
                    raw_blocks = page.get_text("blocks") or []
                    text_blocks = []
                    for b in raw_blocks:
                        if len(b) < 5:
                            continue
                        x0, y0, x1, y1, btxt = b[0], b[1], b[2], b[3], str(b[4] or "").strip()
                        if not btxt:
                            continue
                        # Tablo icine dusen bloklari tekrar ekleme
                        in_table = any(
                            x0 >= tb[0] - 4 and x1 <= tb[2] + 4 and y0 >= tb[1] - 4 and y1 <= tb[3] + 4
                            for tb in table_bboxes
                        )
                        if in_table:
                            continue
                        col_side = "left" if ((x0 + x1) / 2.0) < (page_w * 0.48) else "right"
                        text_blocks.append({"x0": x0, "y0": y0, "side": col_side, "text": btxt})

                    if text_blocks:
                        # Iki sutunlu ust/alt form bloklarini ayri okuyarak karismasini onle
                        text_blocks.sort(key=lambda blk: (round(blk["y0"] / 40.0), 0 if blk["side"] == "left" else 1, blk["x0"]))
                        for blk in text_blocks:
                            page_md_parts.append(blk["text"])
                            all_blocks.append({"page": page_idx + 1, "side": blk["side"], "text": blk["text"]})
                    elif not table_bboxes:
                        # Taranmis PDF sayfasi -> 200 DPI render + RapidOCR
                        pix = page.get_pixmap(dpi=200)
                        ocr_md, ocr_tables, ocr_blocks = cls._ocr_image_bytes(pix.tobytes("png"))
                        if ocr_md:
                            page_md_parts.append(ocr_md)
                        all_tables.extend(ocr_tables)
                        all_blocks.extend(ocr_blocks)

                    all_md.append("\n\n".join(page_md_parts))
            finally:
                doc.close()

            return {
                "filename": filename,
                "format": "pdf",
                "page_count": page_count,
                "markdown": "\n\n".join(all_md).strip(),
                "tables": all_tables,
                "blocks": all_blocks,
            }

        # Duz metin / CSV / JSON / MD fallback
        with open(file_path, "r", encoding="utf-8", errors="replace") as f:
            raw_text = f.read()
        return {
            "filename": filename,
            "format": ext.lstrip(".") or "txt",
            "page_count": 1,
            "markdown": raw_text.strip(),
            "tables": [],
            "blocks": [{"text": raw_text.strip()}],
        }


