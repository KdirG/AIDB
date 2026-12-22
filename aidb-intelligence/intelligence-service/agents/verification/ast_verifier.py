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


from agents.verification.sql_normalizer import split_sql_statements

class AstCoverageVerifier:
    """
    2. Adim (Deterministik Kapsama Denetcisi):
    sqlglot AST kullanarak 1. Adimda cikarilan JSON kuralindaki her zorunlu filtrenin
    uretilen SQL'in WHERE (alt sorgular dahil) agacinda fiziksel olarak bulundugunu dogrular.
    """

    @staticmethod
    def _extract_where_ast_values(sql: str, dialect: str = "mssql") -> Tuple[List[str], str]:
        """
        SQL'i sqlglot ile AST'ye cevirir; tum WHERE (alt sorgular dahil) ve HAVING
        dugumlerindeki literalleri ve ham WHERE SQL metinlerini toplar.
        """
        literals: List[str] = []
        where_texts: List[str] = []

        if sqlglot is not None and exp is not None:
            read_dialect = SQLGLOT_DIALECT_MAP.get((dialect or "mssql").lower())
            tree = None
            try:
                tree = sqlglot.parse_one(sql, read=read_dialect)
            except Exception:
                try:
                    tree = sqlglot.parse_one(sql)
                except Exception:
                    tree = None

            if tree is not None:
                for where_node in tree.find_all(exp.Where):
                    where_texts.append(where_node.sql())
                    for lit in where_node.find_all(exp.Literal):
                        literals.append(str(lit.this))
                for having_node in tree.find_all(exp.Having):
                    where_texts.append(having_node.sql())
                    for lit in having_node.find_all(exp.Literal):
                        literals.append(str(lit.this))
                return literals, "\n".join(where_texts)

        # Fallback: yapisal WHERE bloklari
        for m in re.finditer(r"\bWHERE\b(.+?)(?:\bGROUP\s+BY\b|\bORDER\s+BY\b|\bHAVING\b|\)|;|$)", sql, re.IGNORECASE | re.DOTALL):
            seg = m.group(1)
            where_texts.append(seg)
            literals.extend(_extract_quoted_literals(seg))
            literals.extend(re.findall(r"\b\d+(?:\.\d+)?\b", seg))
        return literals, "\n".join(where_texts)

    @staticmethod
    def _is_numeric_str(val: str) -> bool:
        return bool(re.fullmatch(r"\d+(?:\.\d+)?", val))

    @classmethod
    def _value_matches_where(cls, val_str: str, where_literals_lower: List[str], where_sql_lower: str) -> bool:
        val_lower = val_str.lower()
        if cls._is_numeric_str(val_str):
            try:
                target_num = float(val_str)
            except ValueError:
                target_num = None
            for lit in where_literals_lower:
                if lit == val_lower:
                    return True
                if target_num is not None and cls._is_numeric_str(lit):
                    try:
                        if float(lit) == target_num:
                            return True
                    except ValueError:
                        pass
            return bool(re.search(rf"(?<![0-9.]){re.escape(val_lower)}(?![0-9.])", where_sql_lower))

        found_in_literals = any(val_lower == lit or val_lower in lit for lit in where_literals_lower)
        found_in_where_sql = val_lower in where_sql_lower
        return found_in_literals or found_in_where_sql

    @staticmethod
    def _parse_ast_statement(stmt: str, dialect: str = "mssql"):
        if sqlglot is None or exp is None:
            return None
        read_dialect = SQLGLOT_DIALECT_MAP.get((dialect or "mssql").lower())
        try:
            return sqlglot.parse_one(stmt, read=read_dialect) if read_dialect else sqlglot.parse_one(stmt)
        except Exception:
            try:
                return sqlglot.parse_one(stmt)
            except Exception:
                return None

    @staticmethod
    def _extract_where_ast_columns(sql: str, dialect: str = "mssql") -> Set[str]:
        """
        SQL'in WHERE, HAVING, JOIN ve alt sorgu (Subquery) dugumlerinde fiziksel olarak
        kullanilan tum sutun adlarini (buyuk harfle) dondurur.
        """
        cols: Set[str] = set()
        if sqlglot is not None and exp is not None:
            tree = AstCoverageVerifier._parse_ast_statement(sql, dialect=dialect)
            if tree is not None:
                for node_cls in (exp.Where, exp.Having, exp.Join, exp.Subquery):
                    for node in tree.find_all(node_cls):
                        for col_node in node.find_all(exp.Column):
                            cname = (col_node.name or "").strip().upper()
                            if cname:
                                cols.add(cname)
                return cols

        # Fallback regex: WHERE / JOIN bloklarindaki tanimlayicilar
        for m in re.finditer(r"\b(?:WHERE|JOIN|ON)\b(.+?)(?:\bGROUP\s+BY\b|\bORDER\s+BY\b|;|$)", sql, re.IGNORECASE | re.DOTALL):
            for ident in re.findall(r'["`\[]?([A-Za-z_][A-Za-z0-9_]*)["`\]]?', m.group(1)):
                cols.add(ident.upper())
        return cols

    @classmethod
    def _check_filter_column_and_value(
        cls,
        flt: Dict[str, Any],
        where_lits_low: List[str],
        where_sql_low: str,
        ast_cols_upper: Set[str],
    ) -> Optional[str]:
        """
        Tek bir filtre icin HEM degerin HEM de (varsa) dogrulanmis sutun adinin
        WHERE / Subquery / JOIN AST agacinda fiziksel olarak bulundugunu kontrol eder.
        Hata varsa aciklayici mesaj doner, gectiyse None doner.
        """
        raw_val = flt.get("deger")
        if raw_val is None or str(raw_val).strip() == "":
            return None
        v_str = str(raw_val).strip()
        req_col = str(flt.get("sutun") or "").strip().upper()
        req_tbl = str(flt.get("tablo") or "").strip().upper()
        join_path = str(flt.get("join_path") or "").strip()

        if not cls._value_matches_where(v_str, where_lits_low, where_sql_low):
            return f"değer '{v_str}'"

        # Sutun adi dahil AST kapsama denetimi: LLM baska bir sutuna (orn. GENREID) kestirme yapamaz
        if req_col and req_col not in ast_cols_upper:
            col_label = f"{req_tbl}.{req_col}" if req_tbl else req_col
            path_hint = f" (Zorunlu Join Yolu: {join_path})" if join_path else ""
            return f"sütun '{col_label}'{path_hint}"

        return None

    @classmethod
    def _verify_multi_operation_batch(
        cls,
        sql: str,
        operations: List[Dict[str, Any]],
        dialect: str = "mssql",
    ) -> Tuple[bool, Optional[str]]:
        """
        Coklu islem paketindeki her bir DmlOperation adimini, noktali virgul (;) ile ayrilmis
        karsilik gelen SQL ifadeleriyle adim bazli (step-by-step) AST uzerinden dogrular:
        - INSERT adimlarinda VALUES icindeki degerler kontrol edilir.
        - UPDATE/DELETE adimlarinda YALNIZCA o adimin kendi WHERE filtresi kontrol edilir.
        """
        stmts = split_sql_statements(sql)
        if not stmts:
            return False, "COVERAGE_ERROR: HATA: Çoklu işlem paketi için hiç SQL komutu üretilmedi."

        parsed_stmts = []
        for s in stmts:
            tree = cls._parse_ast_statement(s, dialect=dialect)
            stmt_type = "UNKNOWN"
            tbl_name = ""
            if tree is not None:
                if isinstance(tree, exp.Insert):
                    stmt_type = "INSERT"
                    if isinstance(tree.this, exp.Schema) and tree.this.this is not None:
                        tbl_name = getattr(tree.this.this, "name", "") or ""
                    elif tree.this is not None:
                        tbl_name = getattr(tree.this, "name", "") or ""
                elif isinstance(tree, exp.Update):
                    stmt_type = "UPDATE"
                    tbl_name = getattr(tree.this, "name", "") if tree.this is not None else ""
                elif isinstance(tree, exp.Delete):
                    stmt_type = "DELETE"
                    tbl_name = getattr(tree.this, "name", "") if tree.this is not None else ""
            else:
                up = s.lstrip().upper()
                for k in ("INSERT", "UPDATE", "DELETE"):
                    if up.startswith(k):
                        stmt_type = k
                        break
            parsed_stmts.append({"sql": s, "tree": tree, "type": stmt_type, "table": tbl_name.upper()})

        for op in operations:
            step_no = op.get("step_order", "?")
            op_type = str(op.get("operation_type") or "").upper()
            target_tbl = str(op.get("target_table") or "").strip().upper()

            matching = [
                ps for ps in parsed_stmts
                if ps["type"] == op_type and (not target_tbl or ps["table"] == target_tbl or target_tbl in ps["sql"].upper())
            ]
            if not matching:
                return (
                    False,
                    f"COVERAGE_ERROR: HATA: Adım {step_no} ({op_type} {target_tbl}) için uygun SQL komutu bulunamadı! "
                    "Her bağımsız işlem adımını noktalı virgül (;) ile ayrı bir SQL ifadesi olarak yazın.",
                )

            if op_type == "INSERT":
                # INSERT adiminda VALUES literalleri kontrol edilir (WHERE kosulunda aranmaz!)
                combined_insert_literals = []
                combined_insert_sql = "\n".join(m["sql"] for m in matching).lower()
                for m in matching:
                    if m["tree"] is not None:
                        for lit in m["tree"].find_all(exp.Literal):
                            combined_insert_literals.append(str(lit.this).strip().lower())
                missing_vals = []
                for rec in op.get("records") or []:
                    if not isinstance(rec, dict):
                        continue
                    for col, val in rec.items():
                        if val is None or str(val).strip() == "":
                            continue
                        # PK sutunlari otomatik uretilebilecegi icin yalnizca anlamli alan degerlerini kontrol et
                        if col.upper().endswith("ID") and cls._is_numeric_str(str(val).strip()):
                            continue
                        v_str = str(val).strip()
                        if not cls._value_matches_where(v_str, combined_insert_literals, combined_insert_sql):
                            missing_vals.append(v_str)
                if missing_vals:
                    miss_str = ", ".join(f"'{v}'" for v in missing_vals[:5])
                    return (
                        False,
                        f"COVERAGE_ERROR: HATA: Adım {step_no} (INSERT {target_tbl}) için beklenen değerler ({miss_str}) "
                        "INSERT VALUES bloğunda bulunamadı!",
                    )

            elif op_type in ("UPDATE", "DELETE"):
                step_filters = op.get("filters") or []
                # Yalnizca bu adima ait UPDATE/DELETE ifadesinin kendi WHERE agacini dogrula
                step_matched = False
                last_missing = []
                for m in matching:
                    where_lits, where_sql = cls._extract_where_ast_values(m["sql"], dialect=dialect)
                    ast_cols = cls._extract_where_ast_columns(m["sql"], dialect=dialect)
                    where_lits_low = [v.strip().lower() for v in where_lits]
                    where_sql_low = (where_sql or "").lower()
                    if not where_sql_low.strip():
                        last_missing = ["WHERE"]
                        continue
                    missing = []
                    for flt in step_filters:
                        err_item = cls._check_filter_column_and_value(flt, where_lits_low, where_sql_low, ast_cols)
                        if err_item:
                            missing.append(err_item)
                    if not missing:
                        step_matched = True
                        break
                    last_missing = missing

                if not step_matched:
                    miss_str = ", ".join(last_missing[:5])
                    return (
                        False,
                        f"COVERAGE_ERROR: HATA: Adım {step_no} ({op_type} {target_tbl}) için zorunlu WHERE filtresi/sütunu "
                        f"({miss_str}) ilgili {op_type} sorgusunun WHERE/Subquery/JOIN AST ağacında bulunamadı! "
                        "Başka bir sütunla kestirme yapmadan belirtilen sütun ve şema birleştirme yolunu kullanarak yeniden yazın.",
                    )

        return True, None

    @classmethod
    def verify(
        cls,
        sql: str,
        rule_contract: Optional[Dict[str, Any]],
        dialect: str = "mssql",
    ) -> Tuple[bool, Optional[str]]:
        if not rule_contract:
            return True, None

        # Coklu Islem Paketi (Multi-Operation DML Batch) varsa adim bazli AST dogrulamasi uygula
        batch_ops = rule_contract.get("operations") or []
        if batch_ops:
            return cls._verify_multi_operation_batch(sql, batch_ops, dialect=dialect)

        mandatory_filters = rule_contract.get("zorunlu_filtreler") or []
        if not mandatory_filters:
            return True, None

        where_literals, where_combined_sql = cls._extract_where_ast_values(sql, dialect=dialect)
        ast_cols = cls._extract_where_ast_columns(sql, dialect=dialect)
        where_literals_lower = [v.strip().lower() for v in where_literals]
        where_sql_lower = (where_combined_sql or "").lower()

        # Belgeden zorunlu ID/filtre cikarilmisken WHERE kosulu olmayan genel (FETCH FIRST / LIMIT / TOP) sorguyu reddet
        if not where_sql_lower.strip():
            sample_vals = ", ".join(
                f"'{str(f.get('deger')).strip()}'"
                for f in mandatory_filters[:6]
                if f.get("deger") is not None and str(f.get("deger")).strip()
            )
            return (
                False,
                f"COVERAGE_ERROR: HATA: Belgeden çıkarılan zorunlu ID/filtreler ({sample_vals}) varken "
                "WHERE koşulu olmayan genel bir sorgu (FETCH FIRST / LIMIT / TOP) yazılamaz! "
                "Mutlaka belgedeki bu ID ve değerlere göre WHERE koşulu (Örn: WHERE CUSTOMERID = 1 veya WHERE TRACKID IN (...)) ekleyin.",
            )

        rule_filters = [f for f in mandatory_filters if f.get("kaynak") != "belge_varlik"]
        entity_filters = [f for f in mandatory_filters if f.get("kaynak") == "belge_varlik"]

        missing_filters: List[str] = []
        for filt in rule_filters:
            err_item = cls._check_filter_column_and_value(filt, where_literals_lower, where_sql_lower, ast_cols)
            if err_item:
                missing_filters.append(err_item)

        if missing_filters:
            first_missing = missing_filters[0]
            all_missing = ", ".join(missing_filters)
            return (
                False,
                f"COVERAGE_ERROR: HATA: Çıkarılan kuraldaki {first_missing} filtresi "
                f"(eksikler: {all_missing}) üretilen SQL'in WHERE/Subquery/JOIN AST ağacında bulunamadı! "
                "Başka bir sütunla kestirme yapmadan tam sütun adını ve şema birleştirme yolunu kullanarak sorguyu yeniden yaz.",
            )

        # Belgeden cikarilan somut varlik ID'leri varsa, en az birinin WHERE agacinda kullanilmasi zorunludur
        if entity_filters:
            matched_any_entity = False
            entity_vals = []
            for filt in entity_filters:
                raw_val = filt.get("deger")
                if raw_val is None:
                    continue
                val_str = str(raw_val).strip()
                if not val_str:
                    continue
                entity_vals.append(val_str)
                if cls._value_matches_where(val_str, where_literals_lower, where_sql_lower):
                    matched_any_entity = True
                    break

            if entity_vals and not matched_any_entity:
                sample_vals = ", ".join(f"'{v}'" for v in entity_vals[:6])
                return (
                    False,
                    f"COVERAGE_ERROR: HATA: Belgeden çıkarılan kimlik/değerlerden ({sample_vals}) "
                    "hiçbiri üretilen SQL'in WHERE ağacında bulunamadı! "
                    "Sorguyu belgedeki Müşteri ID veya Ürün/Parça ID'lerine göre WHERE koşulu içerecek şekilde yeniden yaz.",
                )

        return True, None
