import re
import threading
import time
from sqlalchemy import inspect, text
from services.db_connector import detect_db_dialect

SCHEMA_CACHE = {}
schema_lock = threading.Lock()
SCHEMA_CACHE_TTL_SECONDS = 300
HYBRID_RAG_TABLE_THRESHOLD = 25


def _build_oracle_table_catalog(engine):
    """Oracle USER_* sözlük görünümlerinden tablo, kolon, PK ve FK bilgilerini doğrudan çeker."""
    tables_info = {}
    with engine.connect() as conn:
        tbl_rows = conn.execute(text("SELECT table_name FROM user_tables ORDER BY table_name")).fetchall()
        table_names = [r[0] for r in tbl_rows]
        if not table_names:
            return tables_info

        col_rows = conn.execute(
            text("SELECT table_name, column_name FROM user_tab_columns ORDER BY table_name, column_id")
        ).fetchall()
        cols_by_tbl = {}
        for t, c in col_rows:
            cols_by_tbl.setdefault(t, []).append(c)

        pk_rows = conn.execute(
            text("""
                SELECT ac.table_name, acc.column_name
                FROM user_constraints ac
                JOIN user_cons_columns acc ON ac.constraint_name = acc.constraint_name
                WHERE ac.constraint_type = 'P'
                ORDER BY ac.table_name, acc.position
            """)
        ).fetchall()
        pks_by_tbl = {}
        for t, c in pk_rows:
            pks_by_tbl.setdefault(t, []).append(c)

        fk_rows = conn.execute(
            text("""
                SELECT a.table_name, a.column_name, c_pk.table_name AS r_table_name, b.column_name AS r_column_name
                FROM user_cons_columns a
                JOIN user_constraints c ON a.constraint_name = c.constraint_name
                JOIN user_constraints c_pk ON c.r_constraint_name = c_pk.constraint_name
                JOIN user_cons_columns b ON c_pk.constraint_name = b.constraint_name AND a.position = b.position
                WHERE c.constraint_type = 'R'
            """)
        ).fetchall()
        fks_by_tbl = {}
        refs_by_tbl = {}
        for t, col, rt, rcol in fk_rows:
            fks_by_tbl.setdefault(t, []).append(f"{col} -> {rt}.{rcol}")
            refs_by_tbl.setdefault(t, set()).add(rt)

    for table in table_names:
        cols = cols_by_tbl.get(table, [])
        pks = pks_by_tbl.get(table, [])
        fk_strs = fks_by_tbl.get(table, [])
        ref_tables = refs_by_tbl.get(table, set())
        pk_part = f" (PK: {', '.join(pks)})" if pks else ""
        fk_part = f" | FK: [{'; '.join(fk_strs)}]" if fk_strs else ""
        summary = f"Table {table}{pk_part} Columns: {cols}{fk_part}"
        tables_info[table] = {
            "columns": cols,
            "pks": pks,
            "fks": fk_strs,
            "ref_tables": ref_tables,
            "summary": summary,
        }
    return tables_info


def _build_mssql_table_catalog(engine):
    """MSSQL sys.* katalog görünümlerinden tablo, kolon, PK ve FK bilgilerini tek seferde (bulk) çeker."""
    tables_info = {}
    with engine.connect() as conn:
        col_rows = conn.execute(
            text("""
                SELECT t.name AS table_name, c.name AS column_name
                FROM sys.tables t
                JOIN sys.columns c ON t.object_id = c.object_id
                WHERE t.is_ms_shipped = 0
                  AND SCHEMA_NAME(t.schema_id) = COALESCE(SCHEMA_NAME(), 'dbo')
                ORDER BY t.name, c.column_id
            """)
        ).fetchall()
        if not col_rows:
            return tables_info

        cols_by_tbl = {}
        table_names = []
        for t, c in col_rows:
            if t not in cols_by_tbl:
                table_names.append(t)
                cols_by_tbl[t] = []
            cols_by_tbl[t].append(c)

        pk_rows = conn.execute(
            text("""
                SELECT t.name AS table_name, c.name AS column_name
                FROM sys.tables t
                JOIN sys.indexes i ON t.object_id = i.object_id AND i.is_primary_key = 1
                JOIN sys.index_columns ic ON i.object_id = ic.object_id AND i.index_id = ic.index_id
                JOIN sys.columns c ON ic.object_id = c.object_id AND ic.column_id = c.column_id
                WHERE t.is_ms_shipped = 0
                  AND SCHEMA_NAME(t.schema_id) = COALESCE(SCHEMA_NAME(), 'dbo')
                ORDER BY t.name, ic.key_ordinal
            """)
        ).fetchall()
        pks_by_tbl = {}
        for t, c in pk_rows:
            pks_by_tbl.setdefault(t, []).append(c)

        fk_rows = conn.execute(
            text("""
                SELECT
                    tp.name AS table_name,
                    cp.name AS column_name,
                    tr.name AS ref_table_name,
                    cr.name AS ref_column_name
                FROM sys.foreign_keys fk
                JOIN sys.foreign_key_columns fkc ON fk.object_id = fkc.constraint_object_id
                JOIN sys.tables tp ON fkc.parent_object_id = tp.object_id
                JOIN sys.columns cp ON fkc.parent_object_id = cp.object_id AND fkc.parent_column_id = cp.column_id
                JOIN sys.tables tr ON fkc.referenced_object_id = tr.object_id
                JOIN sys.columns cr ON fkc.referenced_object_id = cr.object_id AND fkc.referenced_column_id = cr.column_id
                WHERE tp.is_ms_shipped = 0
                  AND SCHEMA_NAME(tp.schema_id) = COALESCE(SCHEMA_NAME(), 'dbo')
                ORDER BY tp.name, fk.name, fkc.constraint_column_id
            """)
        ).fetchall()
        fks_by_tbl = {}
        refs_by_tbl = {}
        for t, col, rt, rcol in fk_rows:
            fks_by_tbl.setdefault(t, []).append(f"{col} -> {rt}.{rcol}")
            refs_by_tbl.setdefault(t, set()).add(rt)

    for table in table_names:
        cols = cols_by_tbl.get(table, [])
        pks = pks_by_tbl.get(table, [])
        fk_strs = fks_by_tbl.get(table, [])
        ref_tables = refs_by_tbl.get(table, set())
        pk_part = f" (PK: {', '.join(pks)})" if pks else ""
        fk_part = f" | FK: [{'; '.join(fk_strs)}]" if fk_strs else ""
        summary = f"Table [{table}]{pk_part} Columns: {cols}{fk_part}"
        tables_info[table] = {
            "columns": cols,
            "pks": pks,
            "fks": fk_strs,
            "ref_tables": ref_tables,
            "summary": summary,
        }
    return tables_info


def _build_table_catalog(engine):
    dialect_name = (getattr(getattr(engine, "dialect", None), "name", "") or "").lower()
    if "mssql" in dialect_name:
        try:
            mssql_catalog = _build_mssql_table_catalog(engine)
            if mssql_catalog:
                return mssql_catalog
        except Exception as e:
            print(f"[Worker] MSSQL bulk katalog uyarısı, inspector fallback kullanılıyor: {e}")

    inspector = inspect(engine)
    table_names = inspector.get_table_names()
    if not table_names and detect_db_dialect(engine) == "oracle":
        return _build_oracle_table_catalog(engine)

    tables_info = {}
    for table in table_names:
        cols = [c['name'] for c in inspector.get_columns(table)]
        pks = []
        try:
            pk_info = inspector.get_pk_constraint(table)
            pks = pk_info.get('constrained_columns') or []
        except Exception:
            pass

        fk_strs = []
        ref_tables = set()
        try:
            for fk in inspector.get_foreign_keys(table):
                referred_table = fk.get('referred_table')
                constrained_cols = fk.get('constrained_columns') or []
                referred_cols = fk.get('referred_columns') or []
                if referred_table:
                    ref_tables.add(referred_table)
                    left = ", ".join(constrained_cols)
                    right = ", ".join(referred_cols)
                    fk_strs.append(f"{left} -> {referred_table}.{right}")
        except Exception:
            pass

        pk_part = f" (PK: {', '.join(pks)})" if pks else ""
        fk_part = f" | FK: [{'; '.join(fk_strs)}]" if fk_strs else ""
        summary = f"Table [{table}]{pk_part} Columns: {cols}{fk_part}"

        tables_info[table] = {
            "columns": cols,
            "pks": pks,
            "fks": fk_strs,
            "ref_tables": ref_tables,
            "summary": summary,
        }
    return tables_info

def generate_schema_suggestions(tables_info: dict) -> list:
    """Bağlı veritabanının gerçek tabloları, sütunları ve FK ilişkilerinden 3-4 akıllı öneri üretir."""
    if not tables_info:
        return []

    # Partition / sistem benzeri tabloları ayıkla (ör. payment_p2022_01, _history)
    core_tables = [
        t for t in tables_info.keys()
        if not re.search(r"_p\d{4}_\d{2}$|_history$|_backup$|sysdiagrams", t, re.IGNORECASE)
    ]
    if not core_tables:
        core_tables = list(tables_info.keys())

    suggestions = []
    used_tables = set()

    # 1. İlişkisel (FK) Öneri: En çok ilişkili kayda sahip üst tablo analizi
    for child in core_tables:
        refs = list(tables_info[child].get("ref_tables") or [])
        valid_refs = [rt for rt in refs if rt in core_tables and rt.lower() != child.lower()]
        if valid_refs:
            parent = valid_refs[0]
            suggestions.append({
                "icon": "link",
                "labelTr": f"{parent} & {child} Analizi",
                "labelEn": f"{parent} & {child} Analysis",
                "promptTr": f"En çok {child} kaydına sahip ilk 5 {parent} kaydını listele",
                "promptEn": f"List the top 5 {parent} records with the most {child} entries",
            })
            used_tables.add(child)
            used_tables.add(parent)
            break

    # 2. Sayısal / Sıralama Önerisi (Tutar, Fiyat, Süre, Miktar vb.)
    numeric_keywords = ("total", "amount", "price", "fiyat", "tutar", "ucret", "salary", "maas", "length", "duration", "quantity", "adet", "score", "rate")
    for tbl in core_tables:
        cols = tables_info[tbl].get("columns") or []
        match_col = next((c for c in cols if any(k in c.lower() for k in numeric_keywords)), None)
        if match_col:
            suggestions.append({
                "icon": "chart",
                "labelTr": f"En Yüksek {tbl} ({match_col})",
                "labelEn": f"Top {tbl} by {match_col}",
                "promptTr": f"{tbl} tablosunda {match_col} değerine göre en yüksek ilk 10 kaydı sırala",
                "promptEn": f"List the top 10 records from {tbl} ordered by highest {match_col}",
            })
            used_tables.add(tbl)
            break

    # 3. Gruplama / Dağılım Önerisi (Ülke, Şehir, Kategori, Tür, Durum vb.)
    group_keywords = ("country", "city", "ulke", "sehir", "category", "kategori", "genre", "rating", "status", "durum", "type", "tur", "department")
    for tbl in core_tables:
        cols = tables_info[tbl].get("columns") or []
        match_col = next((c for c in cols if any(k in c.lower() for k in group_keywords)), None)
        if match_col:
            suggestions.append({
                "icon": "users",
                "labelTr": f"{tbl} ({match_col} Dağılımı)",
                "labelEn": f"{tbl} by {match_col}",
                "promptTr": f"{tbl} tablosundaki kayıtları {match_col} değerine göre gruplayıp sayılarıyla sırala",
                "promptEn": f"Group {tbl} records by {match_col} and order by count descending",
            })
            used_tables.add(tbl)
            break

    # 4. Hızlı Genel Önizleme (Henüz kullanılmamış ilk ana tablo)
    remaining = [t for t in core_tables if t not in used_tables] or core_tables
    if remaining and len(suggestions) < 4:
        tbl = remaining[0]
        suggestions.append({
            "icon": "table",
            "labelTr": f"{tbl} Kayıtları",
            "labelEn": f"Browse {tbl}",
            "promptTr": f"{tbl} tablosundaki ilk 10 kaydı listele",
            "promptEn": f"List the first 10 records from {tbl}",
        })

    return suggestions[:4]


def get_schema_meta(engine, user_query: str = "", db_url: str = None, vanna_agent=None, threshold=None):
    try:
        cache_key = db_url or str(getattr(engine, 'url', 'default'))
        now = time.time()
        with schema_lock:
            cached = SCHEMA_CACHE.get(cache_key)
            if cached and (now - cached["ts"] < SCHEMA_CACHE_TTL_SECONDS):
                tables_info = cached["tables"]
            else:
                tables_info = None

        if tables_info is None:
            tables_info = _build_table_catalog(engine)
            with schema_lock:
                SCHEMA_CACHE[cache_key] = {"tables": tables_info, "ts": now}

        all_table_names = list(tables_info.keys())

        # Kucuk/Orta veritabanlari (<= 25 tablo): Sifir eksik tablo riski icin tum sema + FK'lar
        eff_threshold = HYBRID_RAG_TABLE_THRESHOLD if threshold is None else threshold
        if len(all_table_names) <= eff_threshold or not user_query or vanna_agent is None:
            meta = "### DATABASE SCHEMA & RELATIONSHIPS:\n"
            for info in tables_info.values():
                meta += info["summary"] + "\n"
            return meta

        # Buyuk veritabanlari (> 25 tablo): ChromaDB RAG + 1-hop FK komsulugu + Tum tablo listesi
        vanna_agent.index_schema_summaries(cache_key, tables_info)
        related_docs = vanna_agent.retrieve_relevant_tables(user_query, n_results=10)

        selected_tables = set()
        for doc in related_docs:
            m = re.search(r'Table\s+\[([^\]]+)\]', str(doc))
            if m and m.group(1) in tables_info:
                selected_tables.add(m.group(1))

        # 1-hop FK komsularini (hem parent hem child) ekle
        neighbors = set()
        for t in selected_tables:
            neighbors.update(tables_info[t]["ref_tables"])
            for other_t, other_info in tables_info.items():
                if t in other_info["ref_tables"]:
                    neighbors.add(other_t)
        selected_tables.update(t for t in neighbors if t in tables_info)

        if not selected_tables:
            selected_tables = set(all_table_names[:eff_threshold])

        meta = f"### ALL TABLE NAMES ({len(all_table_names)}): {all_table_names}\n"
        meta += "### RELEVANT DATABASE SCHEMA & RELATIONSHIPS:\n"
        for t in all_table_names:
            if t in selected_tables:
                meta += tables_info[t]["summary"] + "\n"
        return meta
    except Exception as e:
        return f"Schema Error: {str(e)}"

