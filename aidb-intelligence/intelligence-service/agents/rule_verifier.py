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


def _parse_fk_dependencies_from_schema(schema_context: str) -> Dict[str, set]:
    """
    Sema metninden child_table -> {parent_table, ...} FK bagimlilik grafigini cikarir.
    Ornek: Table [ALBUM] ... | FK: [ARTISTID -> ARTIST.ARTISTID]
    """
    deps: Dict[str, set] = {}
    if not schema_context:
        return deps
    for line in schema_context.splitlines():
        tbl_m = re.search(r"Table\s+\[([^\]]+)\]", line, re.IGNORECASE)
        if not tbl_m:
            continue
        child_tbl = tbl_m.group(1).strip().upper()
        fk_matches = re.findall(r"->\s*([A-Za-z0-9_]+)\.", line)
        for parent_tbl in fk_matches:
            p_up = parent_tbl.strip().upper()
            if p_up and p_up != child_tbl:
                deps.setdefault(child_tbl, set()).add(p_up)
    return deps


def order_operations_by_fk(
    operations: List[DmlOperation],
    schema_context: str = "",
) -> List[DmlOperation]:
    """
    Adimlari Foreign Key hiyerarsisine gore otomatik siralar:
    1) Once ana tablo INSERT'leri (orn. ARTIST -> ALBUM -> TRACK) topolojik sira ile.
    2) En son UPDATE ve DELETE islemleri.
    """
    if not operations:
        return []

    fk_deps = _parse_fk_dependencies_from_schema(schema_context)
    inserts = [(idx, op) for idx, op in enumerate(operations) if op.operation_type.upper() == "INSERT"]
    mutations = [(idx, op) for idx, op in enumerate(operations) if op.operation_type.upper() != "INSERT"]

    # Kahn benzeri topolojik siralama (INSERT adimlari icin)
    ordered_inserts: List[DmlOperation] = []
    remaining = list(inserts)
    placed_tables = set()
    all_insert_tables = {op.target_table.strip().upper() for _, op in inserts}

    while remaining:
        progressed = False
        next_remaining = []
        for idx, op in remaining:
            tbl = op.target_table.strip().upper()
            needed_parents = (fk_deps.get(tbl) or set()) & all_insert_tables
            if needed_parents.issubset(placed_tables):
                ordered_inserts.append(op)
                placed_tables.add(tbl)
                progressed = True
            else:
                next_remaining.append((idx, op))
        if not progressed:
            # Dongusel veya eksik FK durumunda kalanlari mevcut sirada ekle
            ordered_inserts.extend(op for _, op in next_remaining)
            break
        remaining = next_remaining

    # UPDATE ve DELETE islemleri en sona (once UPDATE sonra DELETE, kendi iclerinde orijinal sira)
    ordered_mutations = [
        op for _, op in sorted(
            mutations,
            key=lambda pair: (0 if pair[1].operation_type.upper() == "UPDATE" else 1, pair[0]),
        )
    ]

    final_ops = ordered_inserts + ordered_mutations
    for step_idx, op in enumerate(final_ops, start=1):
        op.step_order = step_idx
    return final_ops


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


class SchemaGraph:
    """
    Vanna / aktif veritabani semasindan (Table [...] Columns: [...] | FK: [...])
    tablo-sutun haritasini ve Foreign Key grafini deterministik olarak cikarir.
    - Column-Entity Grounding: Her filtrenin gercek 'TABLE.COLUMN' ciftini dogrular.
    - Join Path Resolution: Hedef tablo != filtre tablosu ise BFS ile en kisa
      FK birlestirme yolunu (orn. ARTIST -> ALBUM -> TRACK) deterministik cozer.
    """

    def __init__(self, schema_context: str = ""):
        self.tables: Dict[str, Set[str]] = {}
        self.table_pks: Dict[str, List[str]] = {}
        # directed_fks[CHILD_TBL] = [(local_col, parent_tbl, parent_col), ...]
        self.directed_fks: Dict[str, List[Tuple[str, str, str]]] = {}
        # adjacency[TBL] = [(neighbor_tbl, local_col, remote_col), ...]
        self.fk_edges: Dict[str, List[Tuple[str, str, str]]] = {}
        self._parse_schema(schema_context or "")

    def _parse_schema(self, schema_context: str) -> None:
        if not schema_context:
            return
        for line in schema_context.splitlines():
            tbl_m = re.search(r"Table\s+\[([^\]]+)\]", line, re.IGNORECASE)
            if not tbl_m:
                continue
            tbl_name = tbl_m.group(1).strip().upper()
            cols_set = self.tables.setdefault(tbl_name, set())

            # Columns: ['COL1', 'COL2', ...]
            cols_m = re.search(r"Columns:\s*\[([^\]]*)\]", line, re.IGNORECASE)
            if cols_m:
                for raw_c in re.findall(r"['\"]([^'\"]+)['\"]", cols_m.group(1)):
                    c_up = raw_c.strip().upper()
                    if c_up:
                        cols_set.add(c_up)

            # PK: COL
            pk_m = re.search(r"\(PK:\s*([^)]+)\)", line, re.IGNORECASE)
            if pk_m:
                pks_list = self.table_pks.setdefault(tbl_name, [])
                for raw_pk in pk_m.group(1).split(","):
                    pk_up = raw_pk.strip().upper()
                    if pk_up:
                        cols_set.add(pk_up)
                        if pk_up not in pks_list:
                            pks_list.append(pk_up)

            # FK: [LOCAL_COL -> REMOTE_TBL.REMOTE_COL, ...]
            fk_m = re.search(r"FK:\s*\[([^\]]*)\]", line, re.IGNORECASE)
            if fk_m:
                for local_col, remote_tbl, remote_col in re.findall(
                    r"([A-Za-z0-9_]+)\s*->\s*([A-Za-z0-9_]+)\.([A-Za-z0-9_]+)",
                    fk_m.group(1),
                ):
                    lc = local_col.strip().upper()
                    rt = remote_tbl.strip().upper()
                    rc = remote_col.strip().upper()
                    if lc and rt and rc and rt != tbl_name:
                        cols_set.add(lc)
                        self.tables.setdefault(rt, set()).add(rc)
                        edge = (lc, rt, rc)
                        if edge not in self.directed_fks.setdefault(tbl_name, []):
                            self.directed_fks[tbl_name].append(edge)
                        self.fk_edges.setdefault(tbl_name, []).append((rt, lc, rc))
                        self.fk_edges.setdefault(rt, []).append((tbl_name, rc, lc))

    def resolve_join_path(self, target_table: str, filter_table: str) -> Tuple[str, List[str]]:
        """
        BFS ile filter_table -> target_table arasindaki en kisa FK birlestirme yolunu cozer.
        Donus: ("ARTIST -> ALBUM -> TRACK", ["ARTIST.ARTISTID = ALBUM.ARTISTID", "ALBUM.ALBUMID = TRACK.ALBUMID"])
        """
        t_up = (target_table or "").strip().upper()
        f_up = (filter_table or "").strip().upper()
        if not t_up or not f_up or t_up == f_up:
            return "", []
        if f_up not in self.fk_edges or t_up not in self.fk_edges:
            return "", []

        queue = deque([(f_up, [f_up], [])])
        visited = {f_up}
        while queue:
            curr, path_tables, path_conds = queue.popleft()
            for neighbor, local_col, remote_col in self.fk_edges.get(curr, []):
                if neighbor in visited:
                    continue
                new_tables = path_tables + [neighbor]
                new_conds = path_conds + [f"{curr}.{local_col} = {neighbor}.{remote_col}"]
                if neighbor == t_up:
                    return " -> ".join(new_tables), new_conds
                visited.add(neighbor)
                queue.append((neighbor, new_tables, new_conds))
        return "", []

    def ground_filter(self, flt: Dict[str, Any], target_table: str = "") -> Dict[str, Any]:
        """
        Filtredeki (tablo, sutun) ciftini Vanna semasinda dogrular (Column-Entity Grounding).
        Hedef tablo ile filtre tablosu farkliysa deterministik Join Path ekler.
        """
        grounded = dict(flt or {})
        t_target = (target_table or "").strip().upper()
        f_tbl = str(grounded.get("tablo") or "").strip().upper()
        f_col = str(grounded.get("sutun") or "").strip().upper()

        # "TABLE.COLUMN" formatinda geldiyse ayir
        if "." in f_col:
            parts = f_col.split(".", 1)
            if not f_tbl:
                f_tbl = parts[0].strip().upper()
            f_col = parts[1].strip().upper()

        if self.tables and f_col:
            # 1) Verilen tablo gercekte bu sutuna sahip mi?
            if f_tbl and f_tbl in self.tables and f_col in self.tables[f_tbl]:
                grounded["tablo"] = f_tbl
                grounded["sutun"] = f_col
                grounded["grounded"] = True
            # 2) Hedef tabloda bu sutun var mi?
            elif t_target and t_target in self.tables and f_col in self.tables[t_target] and not f_tbl:
                grounded["tablo"] = t_target
                grounded["sutun"] = f_col
                grounded["grounded"] = True
            else:
                # 3) Semada bu sutuna sahip en yakin tabloyu bul (once PK/FK komsulari)
                candidates = [t for t, cols in self.tables.items() if f_col in cols]
                if candidates:
                    best_tbl = candidates[0]
                    if t_target and len(candidates) > 1:
                        # Hedef tabloya en kisa FK yoluna sahip olan tabloyu sec
                        best_len = 999
                        for cand in candidates:
                            if cand == t_target:
                                best_tbl = cand
                                break
                            jp, conds = self.resolve_join_path(t_target, cand)
                            if jp and len(conds) < best_len:
                                best_len = len(conds)
                                best_tbl = cand
                    grounded["tablo"] = best_tbl
                    grounded["sutun"] = f_col
                    grounded["grounded"] = True

        final_tbl = str(grounded.get("tablo") or "").strip().upper()
        final_col = str(grounded.get("sutun") or "").strip().upper()
        if final_tbl and final_col:
            grounded["table_column"] = f"{final_tbl}.{final_col}"

        # Hedef tablo ile filtre tablosu farkliysa deterministik Join Path coz
        if t_target and final_tbl and t_target != final_tbl:
            jp, jconds = self.resolve_join_path(t_target, final_tbl)
            if jp:
                grounded["join_path"] = jp
                grounded["join_conditions"] = jconds

        return grounded

    def build_fk_subquery_hint(self, target_table: str, filter_table: str, filter_col: str) -> str:
        """
        Ornek: target='TRACK', filter_table='ARTIST', filter_col='ARTISTID'
        -> 'ALBUMID IN (SELECT ALBUMID FROM ALBUM WHERE ARTISTID = ...)'
        """
        t_up = (target_table or "").strip().upper()
        f_up = (filter_table or "").strip().upper()
        c_up = (filter_col or "").strip().upper()
        jp, jconds = self.resolve_join_path(t_up, f_up)
        if not jp or not jconds:
            return ""
        # jconds filter_table -> ... -> target_table sirasindadir (orn. ["ARTIST.ARTISTID = ALBUM.ARTISTID", "ALBUM.ALBUMID = TRACK.ALBUMID"])
        # Son kosul target_table ile ara tablo arasindaki FK baglantisidir
        last_cond = jconds[-1]
        parts = [p.strip() for p in last_cond.split("=")]
        if len(parts) == 2:
            left_tbl, left_col = parts[0].split(".", 1)
            right_tbl, right_col = parts[1].split(".", 1)
            if right_tbl == t_up:
                target_fk_col, mid_tbl, mid_col = right_col, left_tbl, left_col
            else:
                target_fk_col, mid_tbl, mid_col = left_col, right_tbl, right_col
            if mid_tbl in self.tables and c_up in self.tables[mid_tbl]:
                return f"{target_fk_col} IN (SELECT {mid_col} FROM {mid_tbl} WHERE {c_up} = ...)"
            return f"{target_fk_col} IN (SELECT {mid_col} FROM {mid_tbl} JOIN {f_up} ON ... WHERE {f_up}.{c_up} = ...)"
        return ""

    def validate_direct_where_columns(
        self,
        target_table: str,
        where_node,
        has_from_or_join: bool = False,
    ) -> Optional[str]:
        """
        UPDATE/DELETE sorgusunun ust-duzey WHERE kosulunda hedef tabloda fiziksel olarak
        bulunmayan bir sutun (orn. TRACK tablosunda dogrudan WHERE ARTISTID = 1) kullanildiysa
        engeller ve deterministik Foreign Key alt sorgu yolunu dondurur.
        """
        if not self.tables or where_node is None or has_from_or_join or exp is None:
            return None
        t_up = (target_table or "").strip().upper()
        if t_up not in self.tables:
            return None
        target_cols = self.tables[t_up]

        # Yalnizca ust-duzey WHERE dugumundeki sutunlari tara (alt sorgu / Select icine inme)
        direct_cols: List[str] = []
        stack = [where_node]
        while stack:
            node = stack.pop()
            if isinstance(node, (exp.Select, exp.Subquery)):
                continue
            if isinstance(node, exp.Column):
                cname = (node.name or "").strip().upper()
                if cname:
                    direct_cols.append(cname)
            else:
                for child in node.iter_expressions():
                    stack.append(child)

        for cname in direct_cols:
            if cname not in target_cols:
                # Bu sutunun gercek sahibi olan tabloyu semada bul
                owner_tbl = next((t for t, cols in self.tables.items() if cname in cols), "")
                jp, _ = self.resolve_join_path(t_up, owner_tbl) if owner_tbl else ("", [])
                subq_hint = self.build_fk_subquery_hint(t_up, owner_tbl, cname) if owner_tbl else ""
                hint_parts = []
                if jp:
                    hint_parts.append(f"Şema Yolu: {jp}")
                if subq_hint:
                    hint_parts.append(f"Örnek: WHERE {subq_hint}")
                hint_str = f" ({' | '.join(hint_parts)})" if hint_parts else ""
                return (
                    f"DATABASE_ERROR: '{cname}' sütunu hedef '{t_up}' tablosunda fiziksel olarak bulunmamaktadır! "
                    f"Doğrudan WHERE {cname} = ... yazamazsınız; mutlaka Foreign Key şema yolunu kullanın{hint_str}."
                )
        return None

    @staticmethod
    def _quote_ident_for_dialect(ident: str, dialect: str) -> str:
        d = (dialect or "").lower()
        if d == "mssql":
            return f"[{ident}]"
        if d == "mysql":
            return f"`{ident}`"
        return f'"{ident}"'

    def validate_referential_completeness(
        self,
        sql: str,
        conn=None,
        dialect: str = "mssql",
    ) -> Optional[str]:
        """
        Referential Completeness Guard (Foreign Key Ust Kayit Butunluk Denetimi):
        Coklu/tekli INSERT paketindeki her satirin FK degerini denetler:
        - FK degeri paketteki daha onceki bir INSERT adiminda olusturuluyorsa GECER.
        - Aksi halde canli veritabanindaki ana tabloda SELECT COUNT(*) ile kontrol edilir.
        - Ne pakette ne de ana tabloda yoksa REFERENTIAL_ERROR doner.
        """
        if not self.directed_fks or sqlglot is None or exp is None or not sql:
            return None

        from sqlalchemy import text as sa_text

        stmts = split_sql_statements(sql)
        if not stmts:
            return None

        # (TABLE_UPPER, COL_UPPER) -> set of normalized string values inserted earlier in this batch
        inserted_in_batch: Dict[Tuple[str, str], Set[str]] = {}
        read_dialect = SQLGLOT_DIALECT_MAP.get((dialect or "mssql").lower())

        for stmt in stmts:
            tree = None
            try:
                tree = sqlglot.parse_one(stmt, read=read_dialect) if read_dialect else sqlglot.parse_one(stmt)
            except Exception:
                try:
                    tree = sqlglot.parse_one(stmt)
                except Exception:
                    tree = None

            if tree is None or not isinstance(tree, exp.Insert):
                continue

            child_tbl = ""
            col_names: List[str] = []
            if isinstance(tree.this, exp.Schema):
                if tree.this.this is not None:
                    child_tbl = (getattr(tree.this.this, "name", "") or "").strip().upper()
                col_names = [(getattr(c, "name", "") or "").strip().upper() for c in (tree.this.expressions or [])]
            elif tree.this is not None:
                child_tbl = (getattr(tree.this, "name", "") or "").strip().upper()

            if not child_tbl or not col_names:
                continue

            values_node = tree.expression
            if not isinstance(values_node, exp.Values):
                continue

            fks = self.directed_fks.get(child_tbl) or []

            for tup in (values_node.expressions or []):
                val_exprs = list(tup.expressions) if hasattr(tup, "expressions") else []
                row_map: Dict[str, str] = {}
                for col_i, cname in enumerate(col_names):
                    if col_i >= len(val_exprs):
                        break
                    v_expr = val_exprs[col_i]
                    if isinstance(v_expr, exp.Null):
                        continue
                    if isinstance(v_expr, exp.Literal):
                        v_str = str(v_expr.this).strip()
                        if v_str != "":
                            row_map[cname] = v_str
                    elif isinstance(v_expr, exp.Neg) and isinstance(v_expr.this, exp.Literal):
                        row_map[cname] = f"-{str(v_expr.this.this).strip()}"

                # 1) Bu satirin tum FK sutunlarini denetle
                for local_col, parent_tbl, parent_col in fks:
                    if local_col not in row_map:
                        continue
                    fk_val = row_map[local_col]
                    # A) Paketteki daha onceki bir INSERT adiminda olusturuldu mu?
                    if fk_val in inserted_in_batch.get((parent_tbl, parent_col), set()):
                        continue

                    # B) Canli veritabanindaki ana tabloda fiziksel olarak mevcut mu? (kilitlemesiz SELECT COUNT(*))
                    exists_in_db = False
                    if conn is not None:
                        q_parent = self._quote_ident_for_dialect(parent_tbl, dialect)
                        q_pcol = self._quote_ident_for_dialect(parent_col, dialect)
                        bind_val: Any = fk_val
                        if re.fullmatch(r"-?\d+", fk_val):
                            bind_val = int(fk_val)
                        try:
                            cnt = conn.execute(
                                sa_text(f"SELECT COUNT(*) FROM {q_parent} WHERE {q_pcol} = :val"),
                                {"val": bind_val},
                            ).scalar()
                            exists_in_db = bool(cnt and int(cnt) > 0)
                        except Exception:
                            # Tablo/sutun buyuk/kucuk harf farki varsa tirnaksiz dene
                            try:
                                cnt = conn.execute(
                                    sa_text(f"SELECT COUNT(*) FROM {parent_tbl} WHERE {parent_col} = :val"),
                                    {"val": bind_val},
                                ).scalar()
                                exists_in_db = bool(cnt and int(cnt) > 0)
                            except Exception:
                                exists_in_db = False

                    if not exists_in_db:
                        return (
                            f"REFERENTIAL_ERROR: '{child_tbl}' kaydı için verilen '{local_col}={fk_val}' "
                            f"ana tabloda ('{parent_tbl}') bulunamadı ve pakette eklenmemiş. "
                            "Belgeden ilgili ana tablo kaydını da çıkarıp ilk sıraya INSERT olarak ekle."
                        )

                # 2) Bu satirda eklenen degerleri sonraki alt tablo INSERT adimlari icin kaydet
                for cname, v_str in row_map.items():
                    inserted_in_batch.setdefault((child_tbl, cname), set()).add(v_str)

        return None

    def resolve_pk_column(self, table_name: str, record_keys: Optional[List[str]] = None) -> str:
        t_up = (table_name or "").strip().upper()
        pks = self.table_pks.get(t_up) or []
        if pks:
            return pks[0]
        # Fallback: tablo adindan tureyen <TABLE>ID veya ID
        if record_keys:
            upper_keys = [k.strip().upper() for k in record_keys]
            if f"{t_up}ID" in upper_keys:
                return f"{t_up}ID"
            if "ID" in upper_keys:
                return "ID"
        return f"{t_up}ID" if t_up else "ID"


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
