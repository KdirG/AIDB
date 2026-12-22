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



def _quote_ident(name: str, dialect: str) -> str:
    d = (dialect or "mssql").lower()
    if d == "mysql":
        return f"`{name}`"
    if d in ("postgresql", "oracle", "firebird"):
        return f'"{name}"'
    return f"[{name}]"


def _sql_literal(val: Any) -> str:
    if val is None or (isinstance(val, str) and val.strip().upper() == "NULL"):
        return "NULL"
    if isinstance(val, bool):
        return "1" if val else "0"
    if isinstance(val, (int, float)):
        return str(val)
    s = str(val).strip()
    if re.match(r"^-?\d+(?:\.\d+)?$", s):
        return s
    return "'" + s.replace("'", "''") + "'"



class SchemaDrivenDocumentMapper:
    """
    Belge turune ozel sabit kod (if/else sablonu) icermeyen,
    tamamen aktif veritabani semasi ve Foreign Key iliskilerine gore
    belgeden hiyerarsik JSON + mevcut kayit eslestirme + FK sirali SQL ureten motor.
    """

    _IMPORT_INTENT_PATTERN = re.compile(
        r"(\b(?:veritaban[ıi]na\s+aktar|aktar|i[cç]eri\s+aktar|ekle|kaydet|i[sş]le|import|insert\s+into)\b)",
        re.IGNORECASE | re.UNICODE,
    )

    @classmethod
    def has_import_intent(cls, question: str) -> bool:
        return bool(question and cls._IMPORT_INTENT_PATTERN.search(question))

    @classmethod
    def _build_schema_mapping_system_prompt(cls, language: str = "tr") -> str:
        is_en = (language or "tr").strip().lower() == "en"
        lang_rule = (
            "LANGUAGE RULE: Write 'summary' and every operation's 'description' strictly in English.\n"
            if is_en
            else "LANGUAGE RULE: Write 'summary' and every operation's 'description' strictly in Turkish (Türkçe).\n"
        )
        return (
            "You are a Schema-Driven Multi-Operation Document-to-Database Mapper.\n"
            f"{lang_rule}"
            "Given a document and the ACTIVE DATABASE SCHEMA (with PKs and FKs), "
            "map EVERY independent action in the document (INSERT, UPDATE, DELETE) into an ordered JSON list matching ONLY real tables and real column names from the schema.\n"
            "Do NOT invent tables or columns that do not exist in the schema.\n"
            "PRESERVE EXPLICIT DOCUMENT VALUES (MANDATORY): If the document explicitly gives a Primary Key value (e.g. ArtistId: 276, AlbumId: 348, TrackId: 3504) or exact text/name (e.g. 'Bosphorus Anatolian Rock'), KEEP those exact values verbatim. NEVER invent placeholder strings like 'New Artist Name', 'Sample Album', or 'New Track'. Only omit a PK column if the document does not provide an ID.\n"
            "NEVER merge IDs of new INSERT records into the WHERE filters of an UPDATE/DELETE operation; keep them as separate independent steps.\n"
            "Order operations in Foreign Key dependency order: parent INSERTs first (e.g., ARTIST -> ALBUM -> TRACK), and UPDATE/DELETE operations last.\n"
            "Output ONLY valid JSON with this exact structure:\n"
            "{\n"
            '  "summary": "Short summary of extracted operations",\n'
            '  "operations": [\n'
            "    {\n"
            '      "step_order": 1,\n'
            '      "role": "parent",\n'
            '      "table": "REAL_PARENT_TABLE",\n'
            '      "target_table": "REAL_PARENT_TABLE",\n'
            '      "action": "INSERT",\n'
            '      "operation_type": "INSERT",\n'
            '      "pk_column": "REAL_PK_COLUMN",\n'
            '      "match_column": "COLUMN_TO_CHECK_IF_EXISTS",\n'
            '      "match_value": "VALUE_FROM_DOCUMENT",\n'
            '      "description": "Short step label",\n'
            '      "record": {"COL1": "VAL1", "COL2": "VAL2"}\n'
            "    },\n"
            "    {\n"
            '      "step_order": 2,\n'
            '      "role": "child",\n'
            '      "table": "REAL_CHILD_TABLE",\n'
            '      "target_table": "REAL_CHILD_TABLE",\n'
            '      "action": "INSERT",\n'
            '      "operation_type": "INSERT",\n'
            '      "fk_column": "REAL_FK_COLUMN",\n'
            '      "parent_table": "REAL_PARENT_TABLE",\n'
            '      "description": "Short step label",\n'
            '      "records": [{"COL_A": "VAL_A", "COL_B": 100}]\n'
            "    },\n"
            "    {\n"
            '      "step_order": 3,\n'
            '      "role": "mutation",\n'
            '      "table": "REAL_TABLE",\n'
            '      "target_table": "REAL_TABLE",\n'
            '      "action": "UPDATE",\n'
            '      "operation_type": "UPDATE",\n'
            '      "description": "Price update rule",\n'
            '      "set_values": {"UNITPRICE": 1.49},\n'
            '      "filters": [{"tablo": "REAL_TABLE", "sutun": "GENREID", "deger": "1"}]\n'
            "    }\n"
            "  ]\n"
            "}\n"
            "Return ONLY raw JSON."
        )

    @staticmethod
    def _build_filter_where_sql(filters: List[Dict[str, Any]], dialect: str) -> str:
        clauses = []
        for flt in filters or []:
            if not isinstance(flt, dict):
                continue
            col = str(flt.get("sutun") or flt.get("column") or "").strip()
            val = flt.get("deger") if "deger" in flt else flt.get("value")
            op_sym = str(flt.get("operator") or "=").strip().upper()
            if op_sym not in ("=", "!=", "<>", ">", ">=", "<", "<=", "LIKE"):
                op_sym = "="
            if col and val is not None and str(val).strip() != "":
                clauses.append(f"{_quote_ident(col, dialect)} {op_sym} {_sql_literal(val)}")
        return " AND ".join(clauses)

    @classmethod
    def _estimate_mutation_affected_count(cls, engine, table_name: str, filters: List[Dict[str, Any]], dialect: str) -> Optional[int]:
        where_sql = cls._build_filter_where_sql(filters, dialect)
        if not where_sql:
            return None
        try:
            q_tbl = _quote_ident(table_name, dialect)
            with engine.connect() as conn:
                cnt = conn.execute(text(f"SELECT COUNT(*) FROM {q_tbl} WHERE {where_sql}")).scalar()
                return int(cnt or 0)
        except Exception as e:
            print(f"[DocToDB] Etkilenen satir tahmini uyarisi ({table_name}): {e}")
            return None

    @classmethod
    def _finalize_plan_from_raw_json(
        cls,
        raw_out: str,
        filename: str,
        dialect: str,
        engine=None,
        extracted_markdown: str = "",
        extraction_mode: str = "local_ocr",
        schema_context: str = "",
    ) -> Dict[str, Any]:
        cleaned = re.sub(r"```json|```", "", raw_out or "", flags=re.IGNORECASE).strip()
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("Belgeden yapılandırılmış JSON şema eşleştirmesi üretilemedi.")

        plan = json.loads(cleaned[start:end + 1])
        operations = plan.get("operations") or []
        if not isinstance(operations, list) or not operations:
            raise ValueError("Belge içeriği aktif veritabanı tablolarıyla eşleştirilemedi.")

        # Alanlari standartlastir (table <-> target_table, action <-> operation_type)
        normalized_ops: List[Dict[str, Any]] = []
        for idx_op, raw_op in enumerate(operations, start=1):
            if not isinstance(raw_op, dict):
                continue
            op = dict(raw_op)
            tbl = str(op.get("table") or op.get("target_table") or "").strip()
            act = str(op.get("action") or op.get("operation_type") or "INSERT").strip().upper()
            if not tbl:
                continue
            op["table"] = tbl
            op["target_table"] = tbl
            op["action"] = act
            op["operation_type"] = act
            if not op.get("role"):
                op["role"] = "mutation" if act in ("UPDATE", "DELETE") else ("child" if op.get("records") else "parent")
            if act == "INSERT" and not op.get("records") and isinstance(op.get("record"), dict) and op["record"]:
                op["records"] = [op["record"]]
            op["step_order"] = int(op.get("step_order") or idx_op)
            normalized_ops.append(op)

        # FK hiyerarsisine gore sirala: once INSERT'ler (parent -> child -> grandchild), en son UPDATE/DELETE
        # + Batch PK Deduplication: ayni tabloya ayni PK ile mukerrer INSERT kopyalarini cikar
        from agents.rule_verifier import DmlOperation, SchemaGraph, _score_record_against_doc, order_operations_by_fk
        sg_for_dedup = SchemaGraph(schema_context)
        best_pk_owner: Dict[Any, Any] = {}
        for op_i, op in enumerate(normalized_ops):
            if op["action"] != "INSERT":
                continue
            tbl_up = op["table"].upper()
            recs_to_scan = [op["record"]] if (op.get("role") == "parent" and isinstance(op.get("record"), dict) and op["record"]) else (op.get("records") or [])
            for rec_i, rec in enumerate(recs_to_scan):
                if not isinstance(rec, dict) or not rec:
                    continue
                pk_col = (op.get("pk_column") or sg_for_dedup.resolve_pk_column(tbl_up, list(rec.keys()))).upper()
                pk_val = cls._get_key_case_insensitive(rec, pk_col)
                if pk_val is None or str(pk_val).strip() == "":
                    continue
                key = (tbl_up, str(pk_val).strip())
                score = _score_record_against_doc(rec, pk_col, extracted_markdown)
                prev = best_pk_owner.get(key)
                if prev is None or score > prev[0]:
                    best_pk_owner[key] = (score, op_i, rec_i)

        deduped_ops: List[Dict[str, Any]] = []
        for op_i, op in enumerate(normalized_ops):
            if op["action"] != "INSERT":
                deduped_ops.append(op)
                continue
            tbl_up = op["table"].upper()
            if op.get("role") == "parent" and isinstance(op.get("record"), dict) and op["record"]:
                rec = op["record"]
                pk_col = (op.get("pk_column") or sg_for_dedup.resolve_pk_column(tbl_up, list(rec.keys()))).upper()
                pk_val = cls._get_key_case_insensitive(rec, pk_col)
                if pk_val is not None and str(pk_val).strip() != "":
                    winner = best_pk_owner.get((tbl_up, str(pk_val).strip()))
                    if winner and (winner[1], winner[2]) != (op_i, 0):
                        continue
                deduped_ops.append(op)
            else:
                kept = []
                for rec_i, rec in enumerate(op.get("records") or []):
                    if not isinstance(rec, dict) or not rec:
                        continue
                    pk_col = (op.get("pk_column") or sg_for_dedup.resolve_pk_column(tbl_up, list(rec.keys()))).upper()
                    pk_val = cls._get_key_case_insensitive(rec, pk_col)
                    if pk_val is not None and str(pk_val).strip() != "":
                        winner = best_pk_owner.get((tbl_up, str(pk_val).strip()))
                        if winner and (winner[1], winner[2]) != (op_i, rec_i):
                            continue
                    kept.append(rec)
                if kept:
                    op["records"] = kept
                    deduped_ops.append(op)
        normalized_ops = deduped_ops

        if len(normalized_ops) > 1:
            dml_proxies = [
                DmlOperation(
                    step_order=i + 1,
                    operation_type="INSERT" if op["action"] in ("INSERT", "MATCH_EXISTING") else op["action"],
                    target_table=op["table"],
                    description=str(i),  # orijinal indeksi koru
                )
                for i, op in enumerate(normalized_ops)
            ]
            ordered_proxies = order_operations_by_fk(dml_proxies, schema_context)
            operations = [normalized_ops[int(p.description)] for p in ordered_proxies]
        else:
            operations = normalized_ops

        for step_idx, op in enumerate(operations, start=1):
            op["step_order"] = step_idx

        # Mevcut kayit eslestirme (veritabaninda zaten varsa ID'sini bul) + Sema Duyarli PK Cozumleme
        matched_parent_ids: Dict[str, Any] = {}
        planned_parent_ids: Dict[str, Any] = {}
        if engine is not None:
            for op in operations:
                if op.get("action") == "INSERT" and op.get("role") == "parent" and op.get("table"):
                    found_id = cls._lookup_existing_record_id(
                        engine,
                        op["table"],
                        op.get("pk_column"),
                        op.get("match_column"),
                        op.get("match_value"),
                        dialect,
                    )
                    if found_id is not None:
                        op["matched_id"] = found_id
                        op["action"] = "MATCH_EXISTING"
                        op["operation_type"] = "MATCH_EXISTING"
                        matched_parent_ids[op["table"].lower()] = found_id
                    else:
                        op["matched_id"] = None

            # Sema Duyarli Primary Key Yonetimi (Durum A: Auto-Increment/Identity/Trigger -> PK cikar,
            # Durum B: Hicbir otomatik sayac yoksa -> COALESCE(MAX(PK), 0) + 1 hesapla)
            for op in operations:
                table_name = op.get("table")
                action = (op.get("action") or "INSERT").upper()
                if not table_name:
                    continue

                if action in ("UPDATE", "DELETE"):
                    est_cnt = cls._estimate_mutation_affected_count(
                        engine, table_name, op.get("filters") or [], dialect
                    )
                    if est_cnt is not None:
                        op["affected_count"] = est_cnt
                    continue

                if action != "INSERT":
                    continue

                pk_meta = cls._inspect_pk_strategy(engine, table_name, dialect)
                if not pk_meta:
                    continue

                pk_col = pk_meta["pk_column"]
                is_auto = pk_meta["auto_generated"]
                op["pk_column"] = pk_col
                op["pk_auto_generated"] = is_auto

                if op.get("role") == "parent" and isinstance(op.get("record"), dict):
                    rec = op["record"]
                    if is_auto:
                        cls._remove_key_case_insensitive(rec, pk_col)
                    else:
                        # Belgede acikca verilmis PK degeri varsa KESINLIKLE koru; yalnizca eksikse MAX+1 hesapla
                        existing_pk = cls._get_key_case_insensitive(rec, pk_col)
                        if existing_pk is not None and str(existing_pk).strip() != "":
                            planned_parent_ids[table_name.lower()] = existing_pk
                        else:
                            next_pk = cls._fetch_next_pk_id(engine, pk_meta["table"], pk_col, dialect)
                            cls._set_key_case_insensitive(rec, pk_col, next_pk)
                            planned_parent_ids[table_name.lower()] = next_pk
                else:
                    recs = op.get("records") or []
                    if not recs:
                        continue
                    if is_auto:
                        for rec in recs:
                            if isinstance(rec, dict):
                                cls._remove_key_case_insensitive(rec, pk_col)
                    else:
                        running_pk = None
                        for rec in recs:
                            if not isinstance(rec, dict):
                                continue
                            existing_pk = cls._get_key_case_insensitive(rec, pk_col)
                            if existing_pk is not None and str(existing_pk).strip() != "":
                                if table_name.lower() not in planned_parent_ids:
                                    planned_parent_ids[table_name.lower()] = existing_pk
                            else:
                                if running_pk is None:
                                    running_pk = cls._fetch_next_pk_id(engine, pk_meta["table"], pk_col, dialect)
                                else:
                                    running_pk += 1
                                cls._set_key_case_insensitive(rec, pk_col, running_pk)
                                if table_name.lower() not in planned_parent_ids:
                                    planned_parent_ids[table_name.lower()] = running_pk

            # Cok katmanli FK baglama (orn. ARTIST -> ALBUM -> TRACK) - yalnizca eksik FK alanlarini doldur, acik degerleri ezme
            for op in operations:
                if op.get("action") == "INSERT" and op.get("parent_table") and op.get("fk_column"):
                    ptbl = str(op["parent_table"]).lower()
                    pid = matched_parent_ids.get(ptbl)
                    if pid is None:
                        pid = planned_parent_ids.get(ptbl)
                    if pid is not None:
                        fk_col = op["fk_column"]
                        if isinstance(op.get("record"), dict):
                            ex_fk = cls._get_key_case_insensitive(op["record"], fk_col)
                            if ex_fk is None or str(ex_fk).strip() == "":
                                cls._set_key_case_insensitive(op["record"], fk_col, pid)
                        for rec in op.get("records") or []:
                            if isinstance(rec, dict):
                                ex_fk = cls._get_key_case_insensitive(rec, fk_col)
                                if ex_fk is None or str(ex_fk).strip() == "":
                                    cls._set_key_case_insensitive(rec, fk_col, pid)

        preview_sqls = cls.build_preview_sql_statements(operations, dialect)

        return {
            "filename": filename,
            "dialect": dialect,
            "extractionMode": extraction_mode,
            "summary": plan.get("summary") or f"{filename} belgesi veritabanı şemasıyla eşleştirildi.",
            "operations": operations,
            "previewSqls": preview_sqls,
            "extractedMarkdown": (extracted_markdown or "")[:2500],
        }

    @classmethod
    def map_document_to_schema(
        cls,
        layout_result: Dict[str, Any],
        schema_context: str,
        engine=None,
        dialect: str = "mssql",
        llm_config: Optional[dict] = None,
        user_query: str = "",
        language: str = "tr",
    ) -> Dict[str, Any]:
        """
        Yerel OCR (DocumentLayoutExtractor) ciktisini aktif veritabani semasina eslestirir.
        """
        doc_markdown = (layout_result.get("markdown") or "")[:6000]
        doc_tables = layout_result.get("tables") or []
        filename = layout_result.get("filename") or "document"

        system_prompt = cls._build_schema_mapping_system_prompt(language=language)
        user_prompt = (
            f"USER REQUEST:\n{user_query or 'Extract document data and map to active database schema.'}\n\n"
            f"ACTIVE DATABASE SCHEMA:\n{schema_context[:5000]}\n\n"
            f"DOCUMENT ({filename}) EXTRACTED CONTENT:\n{doc_markdown}\n\n"
            f"EXTRACTED TABLES JSON:\n{json.dumps(doc_tables[:5], ensure_ascii=False)}"
        )

        from agents.llm_factory import generate_fast_completion
        raw_out = generate_fast_completion(system_prompt, user_prompt, llm_config=llm_config)
        return cls._finalize_plan_from_raw_json(
            raw_out,
            filename=filename,
            dialect=dialect,
            engine=engine,
            extracted_markdown=doc_markdown,
            extraction_mode="local_ocr",
            schema_context=schema_context,
        )

    @classmethod
    def map_document_native_multimodal(
        cls,
        file_path: str,
        schema_context: str,
        engine=None,
        dialect: str = "mssql",
        llm_config: Optional[dict] = None,
        user_query: str = "",
        language: str = "tr",
    ) -> Dict[str, Any]:
        """
        supports_native_vision=True olan bulut multimodal API'ler icin yerel OCR adimini
        TAMAMEN ATLAR; ham PDF/gorseli Base64 olarak dogrudan modele gonderip tek seferde
        Vanna/DB semasina uygun JSON plani uretir.
        """
        filename = os.path.basename(file_path)
        system_prompt = cls._build_schema_mapping_system_prompt(language=language)
        user_prompt = (
            f"USER REQUEST:\n{user_query or 'Read the attached document image/PDF directly and map all structured entities and line items to the active database schema.'}\n\n"
            f"ACTIVE DATABASE SCHEMA:\n{schema_context[:5000]}\n\n"
            f"DOCUMENT FILE: {filename}\n"
            "Read the visual layout, two-column forms, and tables directly from the attached file."
        )

        from agents.llm_factory import generate_multimodal_completion
        raw_out = generate_multimodal_completion(system_prompt, user_prompt, file_path=file_path, llm_config=llm_config)
        return cls._finalize_plan_from_raw_json(
            raw_out,
            filename=filename,
            dialect=dialect,
            engine=engine,
            extracted_markdown="",
            extraction_mode="native_multimodal",
            schema_context=schema_context,
        )

    @staticmethod
    def _get_key_case_insensitive(rec: Dict[str, Any], target_key: str) -> Any:
        if not rec or not target_key:
            return None
        for k, v in rec.items():
            if k.lower() == target_key.lower():
                return v
        return None

    @staticmethod
    def _remove_key_case_insensitive(rec: Dict[str, Any], target_key: str) -> None:
        if not rec or not target_key:
            return
        to_del = [k for k in rec.keys() if k.lower() == target_key.lower()]
        for k in to_del:
            rec.pop(k, None)

    @staticmethod
    def _set_key_case_insensitive(rec: Dict[str, Any], target_key: str, value: Any) -> None:
        if rec is None or not target_key:
            return
        for k in list(rec.keys()):
            if k.lower() == target_key.lower():
                rec[k] = value
                return
        rec[target_key] = value

    @staticmethod
    def _inspect_pk_strategy(engine, table_name: str, dialect: str) -> Optional[Dict[str, Any]]:
        """
        SQLAlchemy inspect(engine) ile hedef tablonun Primary Key sutununu ve
        Auto-Increment / Identity / Trigger / Generator durumunu denetler.
        """
        try:
            insp = inspect(engine)
            all_tables = insp.get_table_names()
            actual_table = next((t for t in all_tables if t.lower() == table_name.lower()), table_name)

            pk_info = insp.get_pk_constraint(actual_table) or {}
            pk_cols = pk_info.get("constrained_columns") or []
            if not pk_cols:
                return None
            pk_col = pk_cols[0]

            cols = insp.get_columns(actual_table) or []
            pk_meta = next((c for c in cols if str(c.get("name", "")).lower() == pk_col.lower()), {})

            is_auto = False
            d_low = (dialect or "").lower()
            engine_dialect = (getattr(getattr(engine, "dialect", None), "name", "") or d_low).lower()

            if pk_meta.get("identity") is not None:
                is_auto = True

            default_str = str(pk_meta.get("default") or "").lower()
            if any(tok in default_str for tok in ("nextval", "seq", "identity", "auto_increment", "gen_id")):
                is_auto = True

            if engine_dialect == "sqlite":
                # SQLite'da yalnizca acik AUTOINCREMENT tanimliysa Durum A kabul et
                with engine.connect() as conn:
                    ddl_row = conn.execute(
                        text("SELECT sql FROM sqlite_master WHERE type='table' AND LOWER(name)=LOWER(:t)"),
                        {"t": actual_table},
                    ).fetchone()
                    if ddl_row and ddl_row[0] and "AUTOINCREMENT" in str(ddl_row[0]).upper():
                        is_auto = True
            else:
                if pk_meta.get("autoincrement") is True:
                    is_auto = True

            # Oracle: Identity sutunu veya BEFORE INSERT trigger kontrolu
            if not is_auto and ("oracle" in d_low or "oracle" in engine_dialect):
                try:
                    with engine.connect() as conn:
                        trig_cnt = conn.execute(
                            text(
                                "SELECT COUNT(*) FROM USER_TRIGGERS "
                                "WHERE UPPER(TABLE_NAME) = UPPER(:t) "
                                "AND UPPER(TRIGGERING_EVENT) LIKE '%INSERT%' "
                                "AND STATUS = 'ENABLED'"
                            ),
                            {"t": actual_table},
                        ).scalar()
                        if trig_cnt and int(trig_cnt) > 0:
                            is_auto = True
                except Exception:
                    pass
                if not is_auto:
                    try:
                        with engine.connect() as conn:
                            id_cnt = conn.execute(
                                text(
                                    "SELECT COUNT(*) FROM USER_TAB_IDENTITY_COLS "
                                    "WHERE UPPER(TABLE_NAME) = UPPER(:t) "
                                    "AND UPPER(COLUMN_NAME) = UPPER(:c)"
                                ),
                                {"t": actual_table, "c": pk_col},
                            ).scalar()
                            if id_cnt and int(id_cnt) > 0:
                                is_auto = True
                    except Exception:
                        pass

            # Firebird: BEFORE INSERT trigger / generator kontrolu
            if not is_auto and ("firebird" in d_low or "firebird" in engine_dialect):
                try:
                    with engine.connect() as conn:
                        fb_cnt = conn.execute(
                            text(
                                "SELECT COUNT(*) FROM RDB$TRIGGERS "
                                "WHERE UPPER(TRIM(RDB$RELATION_NAME)) = UPPER(:t) "
                                "AND RDB$TRIGGER_TYPE IN (1, 17, 25, 113) "
                                "AND COALESCE(RDB$TRIGGER_INACTIVE, 0) = 0 "
                                "AND COALESCE(RDB$SYSTEM_FLAG, 0) = 0"
                            ),
                            {"t": actual_table},
                        ).scalar()
                        if fb_cnt and int(fb_cnt) > 0:
                            is_auto = True
                except Exception:
                    pass

            return {
                "table": actual_table,
                "pk_column": pk_col,
                "auto_generated": is_auto,
            }
        except Exception as e:
            print(f"[DocToDB] PK stratejisi denetleme uyarisi ({table_name}): {e}")
            return None

    @staticmethod
    def _fetch_next_pk_id(engine, table_name: str, pk_column: str, dialect: str) -> int:
        q_tbl = _quote_ident(table_name, dialect)
        q_pk = _quote_ident(pk_column, dialect)
        sql = f"SELECT COALESCE(MAX({q_pk}), 0) + 1 FROM {q_tbl}"
        with engine.connect() as conn:
            val = conn.execute(text(sql)).scalar()
            return int(val or 1)

    @staticmethod
    def _lookup_existing_record_id(
        engine,
        table_name: str,
        pk_column: Optional[str],
        match_column: Optional[str],
        match_value: Any,
        dialect: str,
    ) -> Optional[Any]:
        if not match_column or match_value is None or str(match_value).strip() == "":
            return None
        try:
            pk = pk_column
            if not pk:
                insp = inspect(engine)
                pk_info = insp.get_pk_constraint(table_name)
                pks = (pk_info or {}).get("constrained_columns") or []
                pk = pks[0] if pks else "id"
            q_tbl = _quote_ident(table_name, dialect)
            q_pk = _quote_ident(pk, dialect)
            q_match = _quote_ident(match_column, dialect)
            sql = f"SELECT {q_pk} FROM {q_tbl} WHERE UPPER({q_match}) = UPPER(:val)"
            with engine.connect() as conn:
                row = conn.execute(text(sql), {"val": str(match_value).strip()}).fetchone()
                return row[0] if row else None
        except Exception as e:
            print(f"[DocToDB] Mevcut kayit eslestirme uyarisi ({table_name}): {e}")
            return None

    @classmethod
    def build_preview_sql_statements(cls, operations: List[Dict[str, Any]], dialect: str) -> List[str]:
        stmts: List[str] = []
        for op in operations:
            table = op.get("table") or op.get("target_table")
            action = (op.get("action") or op.get("operation_type") or "INSERT").upper()
            if not table or action == "MATCH_EXISTING":
                continue
            q_tbl = _quote_ident(table, dialect)
            if action == "UPDATE":
                set_vals = op.get("set_values") or op.get("record") or {}
                filters = op.get("filters") or []
                if set_vals and filters:
                    sets = ", ".join(f"{_quote_ident(k, dialect)} = {_sql_literal(v)}" for k, v in set_vals.items())
                    where_sql = cls._build_filter_where_sql(filters, dialect)
                    if sets and where_sql:
                        stmts.append(f"UPDATE {q_tbl} SET {sets} WHERE {where_sql}")
                elif set_vals and op.get("pk_column") and op.get("matched_id") is not None:
                    pk_col = op["pk_column"]
                    sets = ", ".join(
                        f"{_quote_ident(k, dialect)} = {_sql_literal(v)}"
                        for k, v in set_vals.items()
                        if k.lower() != pk_col.lower()
                    )
                    stmts.append(
                        f"UPDATE {q_tbl} SET {sets} WHERE {_quote_ident(pk_col, dialect)} = {_sql_literal(op['matched_id'])}"
                    )
                continue
            if action == "DELETE":
                where_sql = cls._build_filter_where_sql(op.get("filters") or [], dialect)
                if where_sql:
                    stmts.append(f"DELETE FROM {q_tbl} WHERE {where_sql}")
                continue
            if op.get("role") == "parent" and isinstance(op.get("record"), dict) and op["record"]:
                rec = op["record"]
                cols = ", ".join(_quote_ident(k, dialect) for k in rec.keys())
                vals = ", ".join(_sql_literal(v) for v in rec.values())
                stmts.append(f"INSERT INTO {q_tbl} ({cols}) VALUES ({vals})")
            else:
                for rec in op.get("records") or []:
                    if not isinstance(rec, dict) or not rec:
                        continue
                    cols = ", ".join(_quote_ident(k, dialect) for k in rec.keys())
                    vals = ", ".join(_sql_literal(v) for v in rec.values())
                    stmts.append(f"INSERT INTO {q_tbl} ({cols}) VALUES ({vals})")
        return stmts


