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


from agents.verification.sql_normalizer import (
    DmlOperation,
    split_sql_statements,
    strip_sql_line_comments,
)
from agents.verification.schema_graph import SchemaGraph, order_operations_by_fk

_PLACEHOLDER_VALUE_RE = re.compile(
    r"^(?:new\s+\w+|sample\s+\w+|placeholder|unknown|test\s+\w+|untitled|dummy)$",
    re.IGNORECASE,
)

def _score_record_against_doc(record: Dict[str, Any], pk_col: str, doc_context: str) -> Tuple[int, int]:
    """
    Ayni (tablo, PK) degerine sahip mukerrer kayitlar arasinda belgedeki baslik/alan
    etiketleriyle en iyi eslesen gercek kaydi secer.
    """
    doc_low = (doc_context or "").lower()
    pk_up = (pk_col or "").strip().upper()
    doc_matches = 0
    non_empty = 0
    for k, v in (record or {}).items():
        if v is None:
            continue
        v_str = str(v).strip()
        if not v_str:
            continue
        non_empty += 1
        if k.strip().upper() == pk_up:
            continue
        if _PLACEHOLDER_VALUE_RE.match(v_str):
            doc_matches -= 2
            continue
        if doc_low and v_str.lower() in doc_low:
            # Belgede 'Alan: Deger' seklinde acik etiketle geciyorsa ekstra puan
            col_low = k.strip().lower()
            if re.search(rf"{re.escape(col_low)}\s*[:=\-]\s*{re.escape(v_str.lower())}", doc_low):
                doc_matches += 3
            else:
                doc_matches += 2
    return (doc_matches, non_empty)


def deduplicate_insert_operations(
    operations: List[DmlOperation],
    schema_graph: SchemaGraph,
    doc_context: str = "",
    schema_context: str = "",
) -> List[DmlOperation]:
    """
    Batch PK Deduplication (DmlOperation duzeyi):
    Ayni islem paketi icinde ayni tabloya ayni Primary Key degeriyle (orn. ALBUMID=348)
    birden fazla INSERT uretilmesini deterministik olarak engeller; belgeyle en iyi eslesen
    tekil kaydi korur ve FK hiyerarsisine (ARTIST -> ALBUM -> TRACK) gore siralar.
    """
    if not operations:
        return []

    # 1) Her (TABLE_UPPER, PK_VAL_STR) icin en yuksek skorlu kaydi sec
    best_by_pk: Dict[Tuple[str, str], Tuple[Tuple[int, int], int, int]] = {}
    for op_idx, op in enumerate(operations):
        if op.operation_type.upper() != "INSERT":
            continue
        tbl = op.target_table.strip().upper()
        for rec_idx, rec in enumerate(op.records or []):
            if not isinstance(rec, dict) or not rec:
                continue
            pk_col = schema_graph.resolve_pk_column(tbl, list(rec.keys()))
            pk_val = None
            for k, v in rec.items():
                if k.strip().upper() == pk_col and v is not None and str(v).strip() != "":
                    pk_val = str(v).strip()
                    break
            if pk_val is None:
                continue
            key = (tbl, pk_val)
            score = _score_record_against_doc(rec, pk_col, doc_context)
            prev = best_by_pk.get(key)
            if prev is None or score > prev[0]:
                best_by_pk[key] = (score, op_idx, rec_idx)

    # 2) Mukerrer kopyalari cikar, bosalan INSERT adimlarini temizle
    cleaned_ops: List[DmlOperation] = []
    for op_idx, op in enumerate(operations):
        if op.operation_type.upper() != "INSERT":
            cleaned_ops.append(op)
            continue
        tbl = op.target_table.strip().upper()
        kept_recs: List[Dict[str, Any]] = []
        for rec_idx, rec in enumerate(op.records or []):
            if not isinstance(rec, dict) or not rec:
                continue
            pk_col = schema_graph.resolve_pk_column(tbl, list(rec.keys()))
            pk_val = None
            for k, v in rec.items():
                if k.strip().upper() == pk_col and v is not None and str(v).strip() != "":
                    pk_val = str(v).strip()
                    break
            if pk_val is not None:
                winner = best_by_pk.get((tbl, pk_val))
                if winner and (winner[1], winner[2]) != (op_idx, rec_idx):
                    print(f"[BatchPKDedup] Mukerrer INSERT cikarildi: {tbl}.{pk_col}={pk_val}")
                    continue
            kept_recs.append(rec)
        if kept_recs:
            op.records = kept_recs
            cleaned_ops.append(op)

    return order_operations_by_fk(cleaned_ops, schema_context)


def deduplicate_batch_insert_sql(
    sql: str,
    schema_graph: SchemaGraph,
    dialect: str = "mssql",
    doc_context: str = "",
    schema_context: str = "",
) -> str:
    """
    Batch PK Deduplication (SQL duzeyi):
    Noktali virgul ile ayrilmis coklu SQL paketinde ayni (TABLO, PK) icin birden fazla INSERT
    cumlesi varsa belgeyle en iyi eslesen tekil INSERT'i korur, mukerrer kopyayi cikarir
    ve tum INSERT'leri Foreign Key hiyerarsisine (ARTIST -> ALBUM -> TRACK) gore siralar.
    """
    if not sql or sqlglot is None or exp is None:
        return sql

    stmts = split_sql_statements(sql)
    if len(stmts) <= 1:
        return sql

    read_dialect = SQLGLOT_DIALECT_MAP.get((dialect or "mssql").lower())
    entries = []
    best_by_pk: Dict[Tuple[str, str], Tuple[Tuple[int, int], int]] = {}

    for idx, stmt in enumerate(stmts):
        tree = None
        try:
            tree = sqlglot.parse_one(stmt, read=read_dialect) if read_dialect else sqlglot.parse_one(stmt)
        except Exception:
            try:
                tree = sqlglot.parse_one(stmt)
            except Exception:
                tree = None

        entry = {"idx": idx, "sql": stmt, "op_type": "OTHER", "table": "", "pk_key": None}
        if tree is not None and isinstance(tree, exp.Insert):
            entry["op_type"] = "INSERT"
            tbl = ""
            cols: List[str] = []
            if isinstance(tree.this, exp.Schema):
                if tree.this.this is not None:
                    tbl = (getattr(tree.this.this, "name", "") or "").strip().upper()
                cols = [(getattr(c, "name", "") or "").strip().upper() for c in (tree.this.expressions or [])]
            elif tree.this is not None:
                tbl = (getattr(tree.this, "name", "") or "").strip().upper()
            entry["table"] = tbl

            if tbl and cols and isinstance(tree.expression, exp.Values) and len(tree.expression.expressions or []) == 1:
                tup = tree.expression.expressions[0]
                val_exprs = list(tup.expressions) if hasattr(tup, "expressions") else []
                rec: Dict[str, Any] = {}
                for ci, cname in enumerate(cols):
                    if ci >= len(val_exprs):
                        break
                    ve = val_exprs[ci]
                    if isinstance(ve, exp.Literal):
                        rec[cname] = str(ve.this).strip()
                    elif isinstance(ve, exp.Neg) and isinstance(ve.this, exp.Literal):
                        rec[cname] = f"-{str(ve.this.this).strip()}"
                pk_col = schema_graph.resolve_pk_column(tbl, cols)
                pk_val = rec.get(pk_col)
                if pk_val is not None and str(pk_val).strip() != "":
                    pk_key = (tbl, str(pk_val).strip())
                    entry["pk_key"] = pk_key
                    score = _score_record_against_doc(rec, pk_col, doc_context)
                    prev = best_by_pk.get(pk_key)
                    if prev is None or score > prev[0]:
                        best_by_pk[pk_key] = (score, idx)
        elif tree is not None and isinstance(tree, exp.Update):
            entry["op_type"] = "UPDATE"
            entry["table"] = (getattr(tree.this, "name", "") if tree.this is not None else "").upper()
        elif tree is not None and isinstance(tree, exp.Delete):
            entry["op_type"] = "DELETE"
            entry["table"] = (getattr(tree.this, "name", "") if tree.this is not None else "").upper()

        entries.append(entry)

    # Mukerrer PK'li INSERT'leri ele
    deduped = []
    for e in entries:
        if e["pk_key"] is not None:
            winner = best_by_pk.get(e["pk_key"])
            if winner and winner[1] != e["idx"]:
                print(f"[BatchPKDedup] Mukerrer SQL INSERT cikarildi: {e['pk_key'][0]}={e['pk_key'][1]}")
                continue
        deduped.append(e)

    # FK hiyerarsisine gore sirala (once ana -> alt tablo INSERT'leri, en son UPDATE/DELETE)
    proxies = [
        DmlOperation(
            step_order=i + 1,
            operation_type=e["op_type"] if e["op_type"] in ("INSERT", "UPDATE", "DELETE") else "UPDATE",
            target_table=e["table"],
            description=str(i),
        )
        for i, e in enumerate(deduped)
    ]
    ordered_proxies = order_operations_by_fk(proxies, schema_context)
    ordered_sqls = [deduped[int(p.description)]["sql"] for p in ordered_proxies]
    return ";\n".join(ordered_sqls)


