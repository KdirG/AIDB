from collections import deque
from dataclasses import dataclass, field
import json
import re
from typing import Any, Dict, List, Optional, Set, Tuple

try:
    import sqlglot
    from sqlglot import exp
except ImportError:
    sqlglot = None
    exp = None


SQLGLOT_DIALECT_MAP = {
    "mssql": "tsql",
    "postgresql": "postgres",
    "mysql": "mysql",
    "oracle": "oracle",
    "firebird": None,
}


from agents.verification.sql_normalizer import DmlOperation
from agents.verification.schema_graph import SchemaGraph, order_operations_by_fk
from agents.verification.pk_deduplicator import deduplicate_insert_operations

_SECTION_HEADER_RE = re.compile(
    r"^\s*(?:"
    r"#{1,6}\s+\S|"
    r"---\s*FILE:.*---|"
    r"(?:B[öo]l[üu]m|Madde|Ad[ıi]m|Kural|Section|Step|Part|Task|Item)\s*\d+\s*[:\.\-\)]?|"
    r"\d{1,2}\s*[\.\)]\s+[A-ZÇĞİÖŞÜa-zçğıöşü]"
    r")",
    re.IGNORECASE,
)
_HORIZONTAL_RULE_RE = re.compile(r"^\s*[-*_]{3,}\s*$")

def split_document_sections(doc_context: str) -> List[str]:
    """
    Belgeyi herhangi bir sektore ozel kural olmadan mantiksal bolumlere / maddelere /
    tablo bloklarina ayirir (Section Chunking).
    Her bolum bagimsiz bir metin blogu olarak doner; boylece bir maddedeki ID'ler
    diger maddenin cikarma baglamina sizmaz (Context Leakage onlemi).
    """
    if not doc_context or not doc_context.strip():
        return []

    lines = doc_context.splitlines()
    sections: List[str] = []
    current: List[str] = []
    in_table = False

    def _flush():
        text_chunk = "\n".join(current).strip()
        if text_chunk:
            sections.append(text_chunk)

    for line in lines:
        stripped = line.strip()

        # Markdown tablo satirlari bulundugu bolume bagli kalir
        is_table_line = stripped.startswith("|") and stripped.endswith("|")
        if is_table_line:
            in_table = True
            current.append(line)
            continue
        elif in_table and not stripped:
            in_table = False
            current.append(line)
            continue
        else:
            in_table = False

        if _HORIZONTAL_RULE_RE.match(stripped):
            _flush()
            current = []
            continue

        # Yeni mantiksal bolum / madde basligi algilandiysa onceki bolumu kapat
        if _SECTION_HEADER_RE.match(line) and any(ln.strip() for ln in current):
            # Sadece "--- FILE: ... ---" ust basligi tek basina ayri bos bolum olmasin
            if len([ln for ln in current if ln.strip()]) == 1 and current[0].strip().startswith("--- FILE:"):
                current.append(line)
            else:
                _flush()
                current = [line]
            continue

        current.append(line)

    _flush()
    return sections if sections else [doc_context.strip()]



def _extract_markdown_table_insert_ops(doc_context: str, schema_graph: SchemaGraph) -> List[DmlOperation]:
    """
    Belge icinde sutun basliklari ve satirlari olan Markdown veri tablolarini tespit eder
    ve Vanna semasindaki en iyi eslesen hedef tablo icin INSERT DmlOperation olarak cikarir.
    """
    if not doc_context or not schema_graph.tables:
        return []

    lines = [ln.strip() for ln in doc_context.splitlines() if ln.strip()]
    extracted_ops: List[DmlOperation] = []
    idx = 0
    while idx < len(lines) - 2:
        if lines[idx].startswith("|") and lines[idx + 1].startswith("|") and re.match(r"^\|\s*[-:]+", lines[idx + 1]):
            raw_headers = [h.strip() for h in lines[idx].strip("|").split("|")]
            norm_headers = [re.sub(r"[^A-Za-z0-9_]", "", h).upper() for h in raw_headers]

            # Semada en fazla sutunu eslesen hedef tabloyu bul (en az 2 sutun eslesmesi)
            best_tbl = ""
            best_overlap = 0
            best_col_map: Dict[int, str] = {}
            for tbl_name, tbl_cols in schema_graph.tables.items():
                col_map: Dict[int, str] = {}
                for h_i, nh in enumerate(norm_headers):
                    if nh and nh in tbl_cols:
                        col_map[h_i] = nh
                if len(col_map) >= 2 and len(col_map) > best_overlap:
                    best_overlap = len(col_map)
                    best_tbl = tbl_name
                    best_col_map = col_map

            row_idx = idx + 2
            rows: List[Dict[str, Any]] = []
            while row_idx < len(lines) and lines[row_idx].startswith("|"):
                cells = [c.strip() for c in lines[row_idx].strip("|").split("|")]
                if best_tbl and best_col_map:
                    rec: Dict[str, Any] = {}
                    for h_i, real_col in best_col_map.items():
                        if h_i < len(cells) and cells[h_i] != "":
                            rec[real_col] = cells[h_i]
                    if rec:
                        rows.append(rec)
                row_idx += 1

            if best_tbl and rows:
                extracted_ops.append(
                    DmlOperation(
                        step_order=0,
                        operation_type="INSERT",
                        target_table=best_tbl,
                        records=rows,
                        description=f"{best_tbl} veri tablosu satirlari",
                    )
                )
            idx = row_idx
            continue
        idx += 1

    return extracted_ops

_DOC_CTX_REGEX = re.compile(
    r"### EXTERNAL DOCUMENT CONTEXT \(MCP shared-docs\):(.*?)### END OF DOCUMENT CONTEXT",
    re.DOTALL,
)


def extract_document_context(schema_context: str) -> str:
    if not schema_context:
        return ""
    m = _DOC_CTX_REGEX.search(schema_context)
    return m.group(1).strip() if m else ""


def should_run_rule_extraction(user_query: str, schema_context: str) -> bool:
    """
    Harici belge baglami (MCP) veya kosullu UPDATE/DELETE kurali iceren sorularda
    2 asamali (JSON Kural Cikarici -> SQL Uretici -> AST Kapsama Denetcisi) akisi tetikler.
    """
    if extract_document_context(schema_context):
        return True
    q = (user_query or "").lower()
    dml_hints = ("güncelle", "guncelle", "sil", "update", "delete", "kural", "rule", "artır", "artir", "azalt", "indirim")
    return any(h in q for h in dml_hints)


def _extract_quoted_literals(text: str) -> List[str]:
    if not text:
        return []
    found = []
    for m in re.finditer(r"'([^']{2,120})'", text):
        val = m.group(1).strip()
        if val and val not in found:
            found.append(val)
    return found


def _extract_document_entities(doc_context: str) -> List[Dict[str, str]]:
    """
    Yuklenen PDF/gorsel/belge metnindeki somut kayit kimliklerini ve degerlerini
    (Musteri ID, Urun/Parca ID'leri, Fatura No, Toplam Tutar vb.) deterministik olarak cikarir.
    """
    if not doc_context:
        return []

    entities: List[Dict[str, str]] = []
    seen = set()

    def _add(tablo: str, sutun: str, deger: str):
        val = str(deger).strip()
        if not val:
            return
        key = (sutun.upper(), val.lower())
        if key not in seen:
            seen.add(key)
            entities.append({"tablo": tablo, "sutun": sutun, "deger": val, "kaynak": "belge_varlik"})

    # 1) Etiketli ID / No alanlari (orn. "Musteri ID: 1", "TrackId: 5, 12", "Fatura No: 105")
    labeled_id_patterns = [
        (r"(?:M[üu][şs]teri\s*(?:ID|No)|Customer\s*ID|CustomerId)\s*[:=#-]?\s*([0-9]+(?:\s*,\s*[0-9]+)*)", "CUSTOMER", "CUSTOMERID"),
        (r"(?:(?:Par[çc]a|[ÜU]r[üu]n|Kalem)\s*(?:ID|No)|Track\s*ID|TrackId|Product\s*ID|ProductId)\s*[:=#-]?\s*([0-9]+(?:\s*,\s*[0-9]+)*)", "TRACK", "TRACKID"),
        (r"(?:Fatura\s*(?:ID|No)|Invoice\s*(?:ID|No)|InvoiceId)\s*[:=#-]?\s*([0-9]+(?:\s*,\s*[0-9]+)*)", "INVOICE", "INVOICEID"),
        (r"(?:Sipari[şs]\s*(?:ID|No)|Order\s*(?:ID|No)|OrderId)\s*[:=#-]?\s*([0-9]+(?:\s*,\s*[0-9]+)*)", "", "ORDERID"),
    ]
    for pattern, tablo, sutun in labeled_id_patterns:
        for m in re.finditer(pattern, doc_context, re.IGNORECASE):
            for num in re.findall(r"\d+", m.group(1)):
                _add(tablo, sutun, num)

    # 2) Markdown tablo satirlarindaki ID sutunlari (orn. | TrackId | Name | ... -> | 1 | ... |)
    lines = [ln.strip() for ln in doc_context.splitlines() if ln.strip()]
    idx = 0
    while idx < len(lines) - 2:
        if lines[idx].startswith("|") and lines[idx + 1].startswith("|") and re.match(r"^\|\s*[-:]+", lines[idx + 1]):
            headers = [h.strip() for h in lines[idx].strip("|").split("|")]
            id_col_indices = []
            for col_i, h in enumerate(headers):
                h_norm = h.lower().replace("ı", "i").replace("ü", "u").replace("ş", "s").replace("ç", "c").replace("ö", "o")
                if re.search(r"\b(?:track\s*id|trackid|parca\s*id|urun\s*id|product\s*id|productid|kalem\s*id)\b", h_norm):
                    id_col_indices.append((col_i, "TRACK", "TRACKID"))
                elif re.search(r"\b(?:customer\s*id|customerid|musteri\s*id|musteri\s*no)\b", h_norm):
                    id_col_indices.append((col_i, "CUSTOMER", "CUSTOMERID"))
                elif re.search(r"\b(?:invoice\s*id|invoiceid|fatura\s*id|fatura\s*no)\b", h_norm):
                    id_col_indices.append((col_i, "INVOICE", "INVOICEID"))
            row_idx = idx + 2
            while row_idx < len(lines) and lines[row_idx].startswith("|"):
                cells = [c.strip() for c in lines[row_idx].strip("|").split("|")]
                for col_i, tablo, sutun in id_col_indices:
                    if col_i < len(cells):
                        num_match = re.fullmatch(r"\d+", cells[col_i])
                        if num_match:
                            _add(tablo, sutun, num_match.group(0))
                row_idx += 1
            idx = row_idx
            continue
        idx += 1

    # 3) Toplam Tutar / Genel Toplam
    total_pattern = r"(?:Toplam\s*Tutar|Genel\s*Toplam|Fatura\s*Tutar[ıi]|Total\s*Amount)\s*[:=#-]?\s*(?:TL|USD|EUR|\$|€|₺)?\s*([0-9]+(?:[.,][0-9]{1,2})?)"
    for m in re.finditer(total_pattern, doc_context, re.IGNORECASE):
        norm_amount = m.group(1).replace(",", ".")
        _add("", "TOTAL", norm_amount)

    return entities[:20]


def extract_rule_contract(
    user_query: str,
    schema_context: str,
    llm_config: Optional[dict] = None,
) -> Optional[Dict[str, Any]]:
    """
    1. Adim (Kural ve Belge Varlik Cikarici - Structured Output):
    Model SQL yazmaz; yalnizca belge (PDF/gorsel/metin) ve kullanici sorusundan kesin JSON sozlesmesi cikarir:
    {
      "hedef_tablo": "TRACK",
      "guncellenecek_alan": {"UNITPRICE": 1.49},
      "zorunlu_filtreler": [
        {"tablo": "CUSTOMER", "sutun": "CUSTOMERID", "deger": "1"},
        {"tablo": "TRACK", "sutun": "TRACKID", "deger": "5"}
      ]
    }
    """
    if not should_run_rule_extraction(user_query, schema_context):
        return None

    doc_context = extract_document_context(schema_context)
    schema_graph = SchemaGraph(schema_context)
    contract: Dict[str, Any] = {
        "hedef_tablo": "",
        "guncellenecek_alan": {},
        "zorunlu_filtreler": [],
        "operations": [],
        "join_paths": [],
    }

    system_prompt = (
        "You are a Strict Scoped Rule & Document Entity Extraction Engine. DO NOT write SQL.\n"
        "Extract ONLY the database action(s) and/or read filters explicitly described in the CURRENT SECTION below, "
        "grounded to REAL table and column names from DATABASE SCHEMA into valid JSON ONLY.\n"
        "Output ONLY a JSON object with these keys:\n"
        '{\n'
        '  "operations": [\n'
        '    {\n'
        '      "step_order": 1,\n'
        '      "operation_type": "INSERT | UPDATE | DELETE",\n'
        '      "target_table": "TABLE_NAME",\n'
        '      "records": [{"COL1": "VAL1"}],\n'
        '      "set_values": {},\n'
        '      "filters": [{"tablo": "REAL_TABLE", "sutun": "REAL_COLUMN", "deger": "EXACT_VALUE"}],\n'
        '      "description": "Short step description"\n'
        '    }\n'
        '  ],\n'
        '  "hedef_tablo": "TARGET_TABLE_NAME",\n'
        '  "guncellenecek_alan": {"COLUMN_NAME": value},\n'
        '  "zorunlu_filtreler": [\n'
        '    {"tablo": "REAL_TABLE", "sutun": "REAL_COLUMN", "deger": "EXACT_FILTER_VALUE"}\n'
        '  ]\n'
        '}\n'
        "CRITICAL RULES:\n"
        "- Extract ONLY from the provided section; do NOT invent IDs or filters from outside this section.\n"
        "- PRESERVE EXPLICIT VALUES: If the document explicitly provides a Primary Key (e.g. ArtistId: 276, AlbumId: 348, TrackId: 3504) or exact name (e.g. 'Bosphorus Anatolian Rock'), keep those exact values verbatim. NEVER invent placeholder names like 'New Artist Name'.\n"
        "- SINGLE-RECORD & TABLE COMPLETENESS RULE: Extract BOTH multi-row data tables AND single-record definitions written in prose/bullets/headers (e.g. a new parent entity such as a new Artist, Employee, Customer, or Header record) as separate 'INSERT' operations so no parent table record is ever omitted.\n"
        "- DATA TABLE PRESERVATION RULE: If the section contains a data table with column headers and rows (e.g. | TrackId | Name | AlbumId ... |), NEVER convert those table rows into an UPDATE rule! Emit EVERY row as an INSERT operation (operation_type='INSERT', records=[...]) for the matching table, and keep parent table INSERTs (e.g. ARTIST -> ALBUM -> TRACK) in FK order.\n"
        "- EVERY filter MUST include the exact schema-verified 'tablo' and 'sutun' (table.column = value) even if the filter column belongs to a related parent/child table (e.g. target_table='TRACK', filter tablo='ARTIST', sutun='ARTISTID').\n"
        "- NEVER substitute a different column on the target table (e.g. do NOT replace ARTIST.ARTISTID with TRACK.GENREID).\n"
        "- NEVER merge IDs/values of new INSERT records into the WHERE filters of an UPDATE/DELETE operation.\n"
        "- For INSERT operations: populate 'records', keep 'set_values' as {} and 'filters' as [].\n"
        "- For UPDATE operations: populate 'set_values' and 'filters', keep 'records' as [].\n"
        "- For DELETE operations: populate 'filters', keep 'records' as [] and 'set_values' as {}.\n"
        "- If this is a read-only SELECT comparison/verification (no DML write), keep 'operations' as [] and put concrete IDs/values into 'zorunlu_filtreler'.\n"
        "- Return raw JSON only, no markdown explanation."
    )

    sections = split_document_sections(doc_context) if doc_context else ["(none)"]
    parsed_dml_ops: List[DmlOperation] = []
    seen_op_signatures: Set[str] = set()
    collected_filters: List[Dict[str, Any]] = []
    # Sema metninden harici belge blogunu mutlaka temizle ki bolum izolasyonu %100 korunsun (sifir Context Leakage)
    schema_snippet = _DOC_CTX_REGEX.sub("", schema_context or "").strip()[:4000]

    def _parse_section_json(raw_text: str):
        cleaned = re.sub(r"```json|```", "", raw_text or "", flags=re.IGNORECASE).strip()
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start < 0 or end <= start:
            return None
        parsed_obj = json.loads(cleaned[start:end + 1])
        return parsed_obj if isinstance(parsed_obj, dict) else None

    try:
        from agents.llm_factory import generate_fast_completion
        total_sec = len(sections)
        for sec_idx, sec_text in enumerate(sections, start=1):
            sec_header = (
                f"DOCUMENT SECTION {sec_idx}/{total_sec} (ISOLATED - EXTRACT ONLY FROM THIS SECTION):"
                if total_sec > 1
                else "EXTERNAL DOCUMENT:"
            )
            user_msg = (
                f"USER REQUEST:\n{user_query}\n\n"
                f"{sec_header}\n{sec_text}\n\n"
                f"DATABASE SCHEMA:\n{schema_snippet}"
            )
            raw = generate_fast_completion(system_prompt, user_msg, llm_config=llm_config)
            parsed = _parse_section_json(raw)
            if not parsed:
                continue

            if not contract["hedef_tablo"] and parsed.get("hedef_tablo"):
                contract["hedef_tablo"] = str(parsed.get("hedef_tablo") or "").strip()
            if isinstance(parsed.get("guncellenecek_alan"), dict) and parsed["guncellenecek_alan"]:
                contract["guncellenecek_alan"].update(parsed["guncellenecek_alan"])

            if isinstance(parsed.get("zorunlu_filtreler"), list):
                sec_target = str(parsed.get("hedef_tablo") or contract["hedef_tablo"] or "").strip()
                for f in parsed["zorunlu_filtreler"]:
                    if not isinstance(f, dict) or f.get("deger") is None:
                        continue
                    raw_deger = f.get("deger")
                    vals = raw_deger if isinstance(raw_deger, list) else [raw_deger]
                    for item in vals:
                        if item is not None and str(item).strip() != "":
                            grounded_flt = schema_graph.ground_filter(
                                {
                                    "tablo": str(f.get("tablo") or "").strip(),
                                    "sutun": str(f.get("sutun") or "").strip(),
                                    "deger": str(item).strip(),
                                },
                                target_table=sec_target,
                            )
                            collected_filters.append(grounded_flt)

            raw_ops = parsed.get("operations")
            if isinstance(raw_ops, list) and raw_ops:
                for item in raw_ops:
                    if not isinstance(item, dict):
                        continue
                    op_type = str(item.get("operation_type") or item.get("action") or "").strip().upper()
                    target_tbl = str(item.get("target_table") or item.get("table") or "").strip()
                    if op_type not in ("INSERT", "UPDATE", "DELETE") or not target_tbl:
                        continue
                    recs = item.get("records") if isinstance(item.get("records"), list) else []
                    if not recs and isinstance(item.get("record"), dict) and item["record"]:
                        recs = [item["record"]]
                    set_vals = item.get("set_values") if isinstance(item.get("set_values"), dict) else {}
                    raw_filts = item.get("filters") if isinstance(item.get("filters"), list) else []
                    clean_filts = []
                    for flt in raw_filts:
                        if isinstance(flt, dict) and flt.get("deger") is not None and str(flt.get("deger")).strip():
                            grounded_op_flt = schema_graph.ground_filter(
                                {
                                    "tablo": str(flt.get("tablo") or "").strip(),
                                    "sutun": str(flt.get("sutun") or "").strip(),
                                    "deger": str(flt.get("deger")).strip(),
                                },
                                target_table=target_tbl,
                            )
                            clean_filts.append(grounded_op_flt)
                    new_op = DmlOperation(
                        step_order=len(parsed_dml_ops) + 1,
                        operation_type=op_type,
                        target_table=target_tbl,
                        records=[r for r in recs if isinstance(r, dict) and r],
                        set_values=set_vals,
                        filters=clean_filts,
                        description=str(item.get("description") or "").strip(),
                    )
                    op_sig = json.dumps(
                        {
                            "t": new_op.operation_type,
                            "tbl": new_op.target_table.upper(),
                            "r": new_op.records,
                            "s": new_op.set_values,
                            "f": new_op.filters,
                        },
                        sort_keys=True,
                        ensure_ascii=False,
                    )
                    if op_sig not in seen_op_signatures:
                        seen_op_signatures.add(op_sig)
                        parsed_dml_ops.append(new_op)
    except Exception as e:
        print(f"[RuleExtractor] JSON cikarma uyarisi (deterministik yedek devrede): {e}")

    if collected_filters:
        contract["zorunlu_filtreler"] = collected_filters

    # Deterministik Tablo Satiri Koruma (INSERT Ayrimi):
    # Belgede veri tablosu varsa ve kullanici yazma/aktarma/uygulama istiyorsa, LLM tablo satirlarini
    # atlasa veya yanlislikla UPDATE'e cevirse bile ilgili tablo icin INSERT adimi korunur.
    q_low = (user_query or "").lower()
    has_dml_action_intent = bool(parsed_dml_ops) or any(
        w in q_low for w in ("ekle", "aktar", "uygula", "kaydet", "insert", "import", "apply", "güncelle", "guncelle")
    )
    if doc_context and has_dml_action_intent:
        existing_insert_tables = {
            op.target_table.strip().upper()
            for op in parsed_dml_ops
            if op.operation_type.upper() == "INSERT"
        }
        for tbl_ins_op in _extract_markdown_table_insert_ops(doc_context, schema_graph):
            if tbl_ins_op.target_table.upper() not in existing_insert_tables:
                parsed_dml_ops.append(tbl_ins_op)
                existing_insert_tables.add(tbl_ins_op.target_table.upper())

    if parsed_dml_ops:
        ordered = deduplicate_insert_operations(
            parsed_dml_ops,
            schema_graph=schema_graph,
            doc_context=doc_context,
            schema_context=schema_context,
        )
        contract["operations"] = [op.to_dict() for op in ordered]

    # Deterministik guvenlik agi yalnizca coklu islem listesi yoksa tekil kural/varliklar icin devreye girer
    # (Coklu islem paketinde INSERT ID'leri ile UPDATE filtreleri asla birbirine karistirilmaz!)
    if not contract["operations"]:
        existing_vals = {str(f.get("deger", "")).strip().lower() for f in contract["zorunlu_filtreler"]}
        for ent in _extract_document_entities(doc_context):
            if ent["deger"].lower() not in existing_vals:
                contract["zorunlu_filtreler"].append(
                    schema_graph.ground_filter(ent, target_table=contract["hedef_tablo"])
                )
                existing_vals.add(ent["deger"].lower())

        for quoted_val in _extract_quoted_literals(doc_context):
            if quoted_val.lower() not in existing_vals:
                contract["zorunlu_filtreler"].append({
                    "tablo": "",
                    "sutun": "",
                    "deger": quoted_val,
                })
                existing_vals.add(quoted_val.lower())

    # Cozulmus tum Join Path'leri ust duzeyde topla (SQL_Expert_Agent'a acikca iletmek icin)
    seen_paths = set()
    all_flt_sources = list(contract["zorunlu_filtreler"])
    for op_dict in contract["operations"]:
        all_flt_sources.extend(op_dict.get("filters") or [])
    for flt in all_flt_sources:
        jp = flt.get("join_path")
        if jp and jp not in seen_paths:
            seen_paths.add(jp)
            contract["join_paths"].append({
                "path": jp,
                "conditions": flt.get("join_conditions") or [],
                "filter_column": flt.get("table_column") or flt.get("sutun") or "",
            })

    if (
        not contract["operations"]
        and not contract["hedef_tablo"]
        and not contract["guncellenecek_alan"]
        and not contract["zorunlu_filtreler"]
    ):
        return None
    print(f"[RuleExtractor] Cikarilan Kural Sozlesmesi: {json.dumps(contract, ensure_ascii=False)}")
    return contract


