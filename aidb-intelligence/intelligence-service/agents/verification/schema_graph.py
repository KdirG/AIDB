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
)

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


