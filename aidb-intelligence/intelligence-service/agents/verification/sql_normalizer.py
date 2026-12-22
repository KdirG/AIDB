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


@dataclass

class DmlOperation:
    """Tek bir belgedeki bagimsiz bir veritabani islem adimini temsil eder."""
    step_order: int
    operation_type: str  # "INSERT" | "UPDATE" | "DELETE"
    target_table: str
    records: List[Dict[str, Any]] = field(default_factory=list)
    set_values: Dict[str, Any] = field(default_factory=dict)
    filters: List[Dict[str, Any]] = field(default_factory=list)
    description: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "step_order": int(self.step_order),
            "operation_type": str(self.operation_type).upper(),
            "target_table": str(self.target_table).strip(),
            "records": list(self.records or []),
            "set_values": dict(self.set_values or {}),
            "filters": list(self.filters or []),
            "description": str(self.description or "").strip(),
        }


def split_sql_statements(sql: str) -> List[str]:
    """Noktali virgul (;) ile ayrilmis coklu SQL komutlarini tirnak iclerini bozmadan ayirir."""
    if not sql:
        return []
    stmts: List[str] = []
    buf: List[str] = []
    in_single = False
    in_double = False
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch == "'" and not in_double:
            if in_single and i + 1 < n and sql[i + 1] == "'":
                buf.append("''")
                i += 2
                continue
            in_single = not in_single
            buf.append(ch)
        elif ch == '"' and not in_single:
            in_double = not in_double
            buf.append(ch)
        elif ch == ";" and not in_single and not in_double:
            part = "".join(buf).strip()
            if part:
                stmts.append(part)
            buf = []
        else:
            buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        stmts.append(tail)
    return stmts


def strip_sql_line_comments(sql: str) -> str:
    """Tirnak ici metinlere dokunmadan '--' SQL yorum satirlarini temizler."""
    if not sql:
        return ""
    out_lines: List[str] = []
    for line in sql.splitlines():
        in_single = False
        in_double = False
        cut_idx = None
        i = 0
        n = len(line)
        while i < n:
            ch = line[i]
            if ch == "'" and not in_double:
                if in_single and i + 1 < n and line[i + 1] == "'":
                    i += 2
                    continue
                in_single = not in_single
            elif ch == '"' and not in_single:
                in_double = not in_double
            elif ch == "-" and not in_single and not in_double and i + 1 < n and line[i + 1] == "-":
                cut_idx = i
                break
            i += 1
        cleaned_line = line[:cut_idx].rstrip() if cut_idx is not None else line.rstrip()
        if cleaned_line.strip():
            out_lines.append(cleaned_line)
    return "\n".join(out_lines).strip()


def normalize_dml_sql_for_dialect(sql: str, dialect: str = "mssql") -> str:
    """
    1) Tum diyalektlerde '--' yorum satirlarini temizler.
    2) Oracle diyalektinde ORA-00933 hatasina yol acan coklu satirli
       'INSERT INTO T (...) VALUES (...), (...)' ifadelerini otomatik olarak
       her kayit icin ayri 'INSERT INTO T (...) VALUES (...)' cumlelerine boler.
    """
    cleaned = strip_sql_line_comments(sql or "")
    if not cleaned:
        return ""

    stmts = split_sql_statements(cleaned)
    if not stmts:
        return cleaned

    is_oracle = (dialect or "").strip().lower() == "oracle"
    if not is_oracle or sqlglot is None or exp is None:
        return ";\n".join(stmts)

    expanded_stmts: List[str] = []
    for stmt in stmts:
        tree = None
        try:
            tree = sqlglot.parse_one(stmt, read="oracle")
        except Exception:
            try:
                tree = sqlglot.parse_one(stmt)
            except Exception:
                tree = None

        if (
            tree is not None
            and isinstance(tree, exp.Insert)
            and isinstance(tree.expression, exp.Values)
            and len(tree.expression.expressions or []) > 1
        ):
            target_part = tree.this.sql(dialect="oracle")
            for tuple_expr in tree.expression.expressions:
                val_sql = tuple_expr.sql(dialect="oracle")
                expanded_stmts.append(f"INSERT INTO {target_part} VALUES {val_sql}")
        else:
            expanded_stmts.append(stmt)

    return ";\n".join(expanded_stmts)


