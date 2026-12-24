import re
import threading
import time
from sqlalchemy import inspect, text
from services.db_connector import detect_db_dialect

SCHEMA_CACHE = {}
schema_lock = threading.Lock()
SCHEMA_CACHE_TTL_SECONDS = 300
HYBRID_RAG_TABLE_THRESHOLD = 25


def _short_col_type(raw_type) -> str:
    """Compact type label for schema summary without bloating LLM context."""
    s = str(raw_type or "").strip().lower()
    if not s:
        return ""
    base = re.split(r"[\s(]+", s, maxsplit=1)[0]
    aliases = {
        "integer": "int",
        "int4": "int",
        "int8": "bigint",
        "int2": "smallint",
        "character": "varchar",
        "nvarchar": "varchar",
        "varchar2": "varchar",
        "double": "float",
        "boolean": "bool",
        "bit": "bool",
        "datetime": "timestamp",
        "datetime2": "timestamp",
    }
    return aliases.get(base, base)


def _is_auto_or_defaulted(col_info: dict, pk_set_lower: set, dialect_name: str) -> bool:
    if col_info.get("default") is not None:
        return True
    if col_info.get("identity") is not None:
        return True
    auto_inc = col_info.get("autoincrement")
    if auto_inc is True:
        return True
    col_low = (col_info.get("name") or "").lower()
    if col_low in pk_set_lower:
        if auto_inc == "auto" or dialect_name in ("oracle", "firebird"):
            return True
    return False


def _build_oracle_table_catalog(engine):
    """Oracle USER_* sözlük görünümlerinden tablo, kolon, PK ve FK bilgilerini doğrudan çeker."""
    tables_info = {}
    with engine.connect() as conn:
        tbl_rows = conn.execute(text("SELECT table_name FROM user_tables ORDER BY table_name")).fetchall()
        table_names = [r[0] for r in tbl_rows]
        if not table_names:
            return tables_info

        col_rows = conn.execute(
            text("SELECT table_name, column_name, nullable, data_default, data_type FROM user_tab_columns ORDER BY table_name, column_id")
        ).fetchall()
        cols_by_tbl = {}
        req_by_tbl = {}
        for row in col_rows:
            t, c = row[0], row[1]
            cols_by_tbl.setdefault(t, []).append(c)
            if len(row) >= 5:
                nullable, data_default, data_type = row[2], row[3], row[4]
                if str(nullable or "").upper() == "N" and (data_default is None or str(data_default).strip() == ""):
                    req_by_tbl.setdefault(t, []).append((c, _short_col_type(data_type)))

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
        pk_low = {p.lower() for p in pks}
        fk_strs = fks_by_tbl.get(table, [])
        ref_tables = refs_by_tbl.get(table, set())
        required_cols = [
            f"{c}:{t}" if t else c
            for c, t in req_by_tbl.get(table, [])
            if c.lower() not in pk_low
        ]
        pk_part = f" (PK: {', '.join(pks)})" if pks else ""
        fk_part = f" | FK: [{'; '.join(fk_strs)}]" if fk_strs else ""
        req_part = f" | Required: [{', '.join(required_cols)}]" if required_cols else ""
        summary = f"Table {table}{pk_part} Columns: {cols}{fk_part}{req_part}"
        tables_info[table] = {
            "columns": cols,
            "pks": pks,
            "fks": fk_strs,
            "ref_tables": ref_tables,
            "required_cols": required_cols,
            "summary": summary,
        }
    return tables_info


def _build_mssql_table_catalog(engine):
    """MSSQL sys.* katalog görünümlerinden tablo, kolon, PK ve FK bilgilerini tek seferde (bulk) çeker."""
    tables_info = {}
    with engine.connect() as conn:
        col_rows = conn.execute(
            text("""
                SELECT
                    t.name AS table_name,
                    c.name AS column_name,
                    c.is_nullable,
                    c.is_identity,
                    c.default_object_id,
                    TYPE_NAME(c.user_type_id) AS data_type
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
        req_by_tbl = {}
        table_names = []
        for row in col_rows:
            t, c = row[0], row[1]
            if t not in cols_by_tbl:
                table_names.append(t)
                cols_by_tbl[t] = []
            cols_by_tbl[t].append(c)
            if len(row) >= 6:
                is_nullable, is_identity, default_obj_id, data_type = row[2], row[3], row[4], row[5]
                if not is_nullable and not is_identity and not default_obj_id:
                    st = _short_col_type(data_type)
                    req_by_tbl.setdefault(t, []).append(f"{c}:{st}" if st else c)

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
        required_cols = req_by_tbl.get(table, [])
        pk_part = f" (PK: {', '.join(pks)})" if pks else ""
        fk_part = f" | FK: [{'; '.join(fk_strs)}]" if fk_strs else ""
        req_part = f" | Required: [{', '.join(required_cols)}]" if required_cols else ""
        summary = f"Table [{table}]{pk_part} Columns: {cols}{fk_part}{req_part}"
        tables_info[table] = {
            "columns": cols,
            "pks": pks,
            "fks": fk_strs,
            "ref_tables": ref_tables,
            "required_cols": required_cols,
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
        col_defs = inspector.get_columns(table)
        cols = [c['name'] for c in col_defs]
        pks = []
        try:
            pk_info = inspector.get_pk_constraint(table)
            pks = pk_info.get('constrained_columns') or []
        except Exception:
            pass
        pk_low = {p.lower() for p in pks}

        required_cols = []
        for c in col_defs:
            if c.get("nullable") is False and not _is_auto_or_defaulted(c, pk_low, dialect_name):
                st = _short_col_type(c.get("type"))
                required_cols.append(f"{c['name']}:{st}" if st else c['name'])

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
        req_part = f" | Required: [{', '.join(required_cols)}]" if required_cols else ""
        summary = f"Table [{table}]{pk_part} Columns: {cols}{fk_part}{req_part}"

        tables_info[table] = {
            "columns": cols,
            "pks": pks,
            "fks": fk_strs,
            "ref_tables": ref_tables,
            "required_cols": required_cols,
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


def invalidate_schema_cache(cache_key: str = None) -> None:
    """Belirli bir db_url veya tum SCHEMA_CACHE girdilerini temizler."""
    with schema_lock:
        if cache_key:
            SCHEMA_CACHE.pop(cache_key, None)
        else:
            SCHEMA_CACHE.clear()


def _query_mentions_unknown_table(user_query: str, tables_info: dict) -> bool:
    """
    Kullanici sorusunda snake_case bir tablo adi (orn. hr_employee, sales_customer_acct)
    geciyor ancak mevcut SCHEMA_CACHE'teki tablo veya sutunlarda yoksa True doner.
    SSMS/pgAdmin ile arkaplanda yeni tablo eklendiginde otomatik tazelemeyi tetikler.
    """
    if not user_query or not tables_info:
        return False
    known_tables = {t.lower() for t in tables_info.keys()}
    known_cols = set()
    for info in tables_info.values():
        for c in (info.get("columns") or []):
            known_cols.add(str(c).lower())
    candidates = re.findall(r"\b[a-zA-Z][a-zA-Z0-9]*_[a-zA-Z0-9_]+\b", user_query)
    for cand in candidates:
        low = cand.lower()
        if low not in known_tables and low not in known_cols:
            return True
    return False


def get_schema_meta(engine, user_query: str = "", db_url: str = None, vanna_agent=None, threshold=None, force_refresh: bool = False):
    try:
        cache_key = db_url or str(getattr(engine, 'url', 'default'))
        now = time.time()
        tables_info = None
        if not force_refresh:
            with schema_lock:
                cached = SCHEMA_CACHE.get(cache_key)
                if cached and (now - cached["ts"] < SCHEMA_CACHE_TTL_SECONDS):
                    tables_info = cached["tables"]

            # Arkaplanda (SSMS/pgAdmin vb.) yeni tablo eklendiyse otomatik tazele
            if tables_info is not None and _query_mentions_unknown_table(user_query, tables_info):
                print(f"[SchemaService] Sorguda onbellekte olmayan tablo adi algilandi; sema tazeleniyor ({cache_key}).")
                force_refresh = True
                tables_info = None

        rebuilt = False
        if tables_info is None:
            tables_info = _build_table_catalog(engine)
            rebuilt = True
            with schema_lock:
                SCHEMA_CACHE[cache_key] = {"tables": tables_info, "ts": now}

        all_table_names = list(tables_info.keys())
        eff_threshold = HYBRID_RAG_TABLE_THRESHOLD if threshold is None else threshold

        # CONNECT aninda (> threshold ise) ChromaDB indeksini de hemen tazele
        if len(all_table_names) > eff_threshold and vanna_agent is not None and (rebuilt or force_refresh):
            vanna_agent.index_schema_summaries(cache_key, tables_info, force_refresh=force_refresh)

        # Kucuk/Orta veritabanlari (<= 25 tablo): Sifir eksik tablo riski icin tum sema + FK'lar
        if len(all_table_names) <= eff_threshold or not user_query or vanna_agent is None:
            meta = "### DATABASE SCHEMA & RELATIONSHIPS:\n"
            for info in tables_info.values():
                meta += info["summary"] + "\n"
            return meta

        # Buyuk veritabanlari (> 25 tablo): ChromaDB RAG + 1-hop FK komsulugu + Tum tablo listesi
        if not rebuilt and not force_refresh:
            vanna_agent.index_schema_summaries(cache_key, tables_info)
        related_docs = vanna_agent.retrieve_relevant_tables(user_query, n_results=10)

        selected_tables = set()
        for doc in related_docs:
            m = re.search(r'Table\s+\[([^\]]+)\]', str(doc))
            if m and m.group(1) in tables_info:
                selected_tables.add(m.group(1))

        # Soruda acikca adi gecen tablolari da dogrudan dahil et (RAG kacirsa bile garantiye al)
        for t in all_table_names:
            if re.search(rf"\b{re.escape(t)}\b", user_query, re.IGNORECASE):
                selected_tables.add(t)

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
