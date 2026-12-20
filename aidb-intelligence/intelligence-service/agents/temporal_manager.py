import re
from typing import Dict, List, Optional, Tuple
from sqlalchemy import inspect, text


def quote_id(name: str, dialect: str) -> str:
    d = (dialect or "mssql").lower()
    if d == "mysql":
        return f"`{name}`"
    if d in ("postgresql", "oracle", "firebird"):
        return f'"{name}"'
    return f"[{name}]"


def history_table_name(table_name: str, dialect: str) -> str:
    d = (dialect or "mssql").lower()
    if d in ("oracle", "firebird"):
        return f"{table_name}_HISTORY"
    return f"{table_name}_History" if d == "mssql" else f"{table_name}_history"


def _strip_quotes(name: str) -> str:
    if not name:
        return ""
    s = name.strip()
    if (s.startswith("[") and s.endswith("]")) or (s.startswith('"') and s.endswith('"')) or (s.startswith("`") and s.endswith("`")):
        return s[1:-1]
    return s


def extract_table_name_from_sql(sql: str) -> Optional[str]:
    if not sql:
        return None
    # FROM [Table] / "Table" / `Table` / schema.Table
    m_from = re.search(
        r'\bFROM\s+(?:[\["`]?[\w\u00C0-\u017F]+[\]"`]?\.)?[\["`]?([A-Za-z_\u00C0-\u017F][\w\u00C0-\u017F]*)[\]"`]?',
        sql,
        re.IGNORECASE | re.UNICODE,
    )
    if m_from:
        return _strip_quotes(m_from.group(1))
    m_dml = re.search(
        r'\b(?:UPDATE|INTO)\s+(?:[\["`]?[\w\u00C0-\u017F]+[\]"`]?\.)?[\["`]?([A-Za-z_\u00C0-\u017F][\w\u00C0-\u017F]*)[\]"`]?',
        sql,
        re.IGNORECASE | re.UNICODE,
    )
    if m_dml:
        return _strip_quotes(m_dml.group(1))
    return None


def _get_table_columns(engine, table_name: str, dialect: str) -> List[str]:
    d = (dialect or "mssql").lower()
    try:
        inspector = inspect(engine)
        cols = [c["name"] for c in inspector.get_columns(table_name)]
        if cols:
            return cols
    except Exception:
        pass

    if d == "oracle":
        try:
            with engine.connect() as conn:
                rows = conn.execute(
                    text("SELECT column_name FROM user_tab_columns WHERE UPPER(table_name) = UPPER(:t) ORDER BY column_id"),
                    {"t": table_name},
                ).fetchall()
                return [r[0] for r in rows]
        except Exception:
            pass
    return []


def build_temporal_setup_statements(table_name: str, columns: List[str], dialect: str) -> List[str]:
    """
    Secilen veritabani lehcesine uygun Temporal Table / Shadow History + Trigger
    DDL ifadelerini uretir.
    Desteklenen lehceler: mssql, postgresql, mysql, oracle, firebird.
    """
    d = (dialect or "mssql").lower()
    q_tbl = quote_id(table_name, d)
    hist_name = history_table_name(table_name, d)
    q_hist = quote_id(hist_name, d)
    safe_ident = re.sub(r"[^A-Za-z0-9_]", "_", table_name)

    if d == "mssql":
        return [
            (
                f"ALTER TABLE {q_tbl} ADD "
                "SysStartTime DATETIME2 GENERATED ALWAYS AS ROW START HIDDEN NOT NULL DEFAULT SYSUTCDATETIME(), "
                "SysEndTime DATETIME2 GENERATED ALWAYS AS ROW END HIDDEN NOT NULL DEFAULT CONVERT(DATETIME2, '9999-12-31 23:59:59.9999999'), "
                "PERIOD FOR SYSTEM_TIME (SysStartTime, SysEndTime);"
            ),
            f"ALTER TABLE {q_tbl} SET (SYSTEM_VERSIONING = ON (HISTORY_TABLE = dbo.{q_hist}));",
        ]

    if d == "postgresql":
        col_list = ", ".join(quote_id(c, d) for c in columns)
        old_list = ", ".join(f"OLD.{quote_id(c, d)}" for c in columns)
        fn_name = f"aidb_temporal_fn_{safe_ident.lower()}"
        trg_name = f"aidb_temporal_trg_{safe_ident.lower()}"
        return [
            (
                f"CREATE TABLE IF NOT EXISTS {q_hist} AS "
                f'SELECT *, NOW()::timestamp AS "SysStartTime", NOW()::timestamp AS "SysEndTime" '
                f"FROM {q_tbl} WHERE 1 = 0"
            ),
            (
                f"CREATE OR REPLACE FUNCTION {fn_name}() RETURNS TRIGGER AS $$ "
                f"BEGIN "
                f'INSERT INTO {q_hist} ({col_list}, "SysStartTime", "SysEndTime") '
                f"VALUES ({old_list}, NOW()::timestamp, NOW()::timestamp); "
                f"IF TG_OP = 'DELETE' THEN RETURN OLD; END IF; "
                f"RETURN NEW; "
                f"END; $$ LANGUAGE plpgsql"
            ),
            f"DROP TRIGGER IF EXISTS {trg_name} ON {q_tbl}",
            (
                f"CREATE TRIGGER {trg_name} "
                f"BEFORE UPDATE OR DELETE ON {q_tbl} "
                f"FOR EACH ROW EXECUTE FUNCTION {fn_name}()"
            ),
        ]

    if d == "mysql":
        col_list = ", ".join(quote_id(c, d) for c in columns)
        old_list = ", ".join(f"OLD.{quote_id(c, d)}" for c in columns)
        trg_upd = f"aidb_temporal_upd_{safe_ident.lower()}"
        trg_del = f"aidb_temporal_del_{safe_ident.lower()}"
        return [
            (
                f"CREATE TABLE IF NOT EXISTS {q_hist} AS "
                f"SELECT t.*, CURRENT_TIMESTAMP AS `SysStartTime`, CURRENT_TIMESTAMP AS `SysEndTime` "
                f"FROM {q_tbl} t WHERE 1 = 0"
            ),
            f"DROP TRIGGER IF EXISTS `{trg_upd}`",
            (
                f"CREATE TRIGGER `{trg_upd}` BEFORE UPDATE ON {q_tbl} "
                f"FOR EACH ROW "
                f"INSERT INTO {q_hist} ({col_list}, `SysStartTime`, `SysEndTime`) "
                f"VALUES ({old_list}, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            ),
            f"DROP TRIGGER IF EXISTS `{trg_del}`",
            (
                f"CREATE TRIGGER `{trg_del}` BEFORE DELETE ON {q_tbl} "
                f"FOR EACH ROW "
                f"INSERT INTO {q_hist} ({col_list}, `SysStartTime`, `SysEndTime`) "
                f"VALUES ({old_list}, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            ),
        ]

    if d == "oracle":
        col_list = ", ".join(quote_id(c, d) for c in columns)
        old_list = ", ".join(f":OLD.{quote_id(c, d)}" for c in columns)
        trg_name = f"AIDB_TMP_{safe_ident.upper()[:20]}"
        return [
            (
                f"CREATE TABLE {q_hist} AS "
                f'SELECT t.*, CAST(SYSTIMESTAMP AS TIMESTAMP) AS "SysStartTime", CAST(SYSTIMESTAMP AS TIMESTAMP) AS "SysEndTime" '
                f"FROM {q_tbl} t WHERE 1 = 0"
            ),
            (
                f"CREATE OR REPLACE TRIGGER {trg_name} "
                f"BEFORE UPDATE OR DELETE ON {q_tbl} "
                f"FOR EACH ROW "
                f"BEGIN "
                f'INSERT INTO {q_hist} ({col_list}, "SysStartTime", "SysEndTime") '
                f"VALUES ({old_list}, SYSTIMESTAMP, SYSTIMESTAMP); "
                f"END;"
            ),
        ]

    if d == "firebird":
        col_list = ", ".join(quote_id(c, d) for c in columns)
        old_list = ", ".join(f"OLD.{quote_id(c, d)}" for c in columns)
        trg_name = f"AIDB_TMP_{safe_ident.upper()[:20]}"
        # Firebird'de CREATE TABLE AS yok; DDL alanlari tablo metadata'sindan olusturulur
        col_defs = ", ".join(f"{quote_id(c, d)} VARCHAR(500)" for c in columns)
        return [
            (
                f"CREATE TABLE {q_hist} ({col_defs}, "
                '"SysStartTime" TIMESTAMP, "SysEndTime" TIMESTAMP)'
            ),
            (
                f"CREATE OR ALTER TRIGGER {trg_name} FOR {q_tbl} "
                f"ACTIVE BEFORE UPDATE OR DELETE POSITION 0 AS "
                f"BEGIN "
                f'INSERT INTO {q_hist} ({col_list}, "SysStartTime", "SysEndTime") '
                f"VALUES ({old_list}, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP); "
                f"END"
            ),
        ]

    return []


def ensure_temporal_versioning(engine, table_name: str, dialect: str) -> bool:
    """
    Hedef tabloda temporal versiyonlama yoksa otomatik olarak aktif eder.
    - MSSQL: Native SYSTEM_VERSIONING = ON
    - PostgreSQL / MySQL / Oracle / Firebird: Shadow _history tablosu + BEFORE UPDATE/DELETE trigger
    """
    d = (dialect or "mssql").lower()
    try:
        if d == "mssql":
            with engine.begin() as conn:
                check_sql = "SELECT temporal_type FROM sys.tables WHERE object_id = OBJECT_ID(:t)"
                res = conn.execute(text(check_sql), {"t": table_name}).scalar()
                if res == 0:
                    stmts = build_temporal_setup_statements(table_name, [], d)
                    for stmt in stmts:
                        conn.execute(text(stmt))
                    print(f"[Temporal] MSSQL native temporal aktif edildi: {table_name}")
            return True

        columns = _get_table_columns(engine, table_name, d)
        if not columns:
            print(f"[Temporal] Tablo kolonlari okunamadi, atlandi: {table_name} ({d})")
            return False

        stmts = build_temporal_setup_statements(table_name, columns, d)
        if not stmts:
            return False

        if d == "oracle":
            hist_name = history_table_name(table_name, d)
            with engine.begin() as conn:
                exists = conn.execute(
                    text("SELECT COUNT(*) FROM user_tables WHERE UPPER(table_name) = UPPER(:t)"),
                    {"t": hist_name},
                ).scalar()
                if not exists:
                    conn.execute(text(stmts[0]))
                conn.execute(text(stmts[1]))
            print(f"[Temporal] Oracle temporal history + trigger hazir: {table_name}")
            return True

        if d == "firebird":
            hist_name = history_table_name(table_name, d)
            with engine.begin() as conn:
                exists = conn.execute(
                    text("SELECT COUNT(*) FROM RDB$RELATIONS WHERE TRIM(UPPER(RDB$RELATION_NAME)) = UPPER(:t)"),
                    {"t": hist_name},
                ).scalar()
                if not exists:
                    conn.execute(text(stmts[0]))
                conn.execute(text(stmts[1]))
            print(f"[Temporal] Firebird temporal history + trigger hazir: {table_name}")
            return True

        # PostgreSQL & MySQL
        with engine.begin() as conn:
            for stmt in stmts:
                conn.execute(text(stmt))
        print(f"[Temporal] {d.upper()} temporal history + trigger hazir: {table_name}")
        return True
    except Exception as e:
        print(f"[Temporal] Otomatik temporal yapilandirma uyarisi ({d}/{table_name}): {e}")
        return False


def build_archive_sql(table_name: str, dialect: str, limit: int = 100) -> str:
    """
    Tum tablonun temporal gecmisini (canli + gecmis satirlar) lehceye uygun SQL ile getirir.
    """
    d = (dialect or "mssql").lower()
    q_tbl = quote_id(table_name, d)
    q_hist = quote_id(history_table_name(table_name, d), d)

    if d == "mssql":
        return (
            f"SELECT TOP {limit} *, SysStartTime, SysEndTime FROM {q_tbl} FOR SYSTEM_TIME ALL "
            "ORDER BY CASE WHEN SysEndTime >= '9999-12-31' THEN SysStartTime ELSE SysEndTime END DESC"
        )

    if d == "postgresql":
        return (
            f"SELECT * FROM ("
            f"SELECT *, NOW()::timestamp AS \"SysStartTime\", TIMESTAMP '9999-12-31 23:59:59' AS \"SysEndTime\" FROM {q_tbl} "
            f"UNION ALL "
            f"SELECT * FROM {q_hist}"
            f") AS _aidb_hist "
            f'ORDER BY "SysEndTime" DESC LIMIT {limit}'
        )

    if d == "mysql":
        return (
            f"SELECT * FROM ("
            f"SELECT t.*, CURRENT_TIMESTAMP AS `SysStartTime`, TIMESTAMP('9999-12-31 23:59:59') AS `SysEndTime` FROM {q_tbl} t "
            f"UNION ALL "
            f"SELECT * FROM {q_hist}"
            f") AS _aidb_hist "
            f"ORDER BY `SysEndTime` DESC LIMIT {limit}"
        )

    if d == "oracle":
        return (
            f"SELECT * FROM ("
            f'SELECT t.*, CAST(SYSTIMESTAMP AS TIMESTAMP) AS "SysStartTime", TIMESTAMP \'9999-12-31 23:59:59\' AS "SysEndTime" FROM {q_tbl} t '
            f"UNION ALL "
            f"SELECT * FROM {q_hist}"
            f') ORDER BY "SysEndTime" DESC FETCH FIRST {limit} ROWS ONLY'
        )

    if d == "firebird":
        return (
            f"SELECT FIRST {limit} * FROM ("
            f'SELECT t.*, CURRENT_TIMESTAMP AS "SysStartTime", TIMESTAMP \'9999-12-31 23:59:59\' AS "SysEndTime" FROM {q_tbl} t '
            f"UNION ALL "
            f"SELECT * FROM {q_hist}"
            f') ORDER BY "SysEndTime" DESC'
        )

    return f"SELECT * FROM {q_tbl}"


def _format_pk_literal(pk_val) -> str:
    if isinstance(pk_val, str):
        clean = pk_val.replace("'", "''")
        return f"'{clean}'"
    return str(pk_val)


def build_row_history_sql(table_name: str, pk_col: str, pk_val, dialect: str) -> str:
    """
    Tek bir satirin tum temporal versiyon gecmisini lehceye uygun SQL ile getirir.
    """
    d = (dialect or "mssql").lower()
    q_tbl = quote_id(table_name, d)
    q_hist = quote_id(history_table_name(table_name, d), d)
    q_pk = quote_id(pk_col, d)
    val_sql = _format_pk_literal(pk_val)

    if d == "mssql":
        return (
            f"SELECT *, SysStartTime, SysEndTime FROM {q_tbl} FOR SYSTEM_TIME ALL "
            f"WHERE {q_pk} = {val_sql} "
            "ORDER BY CASE WHEN SysEndTime >= '9999-12-31' THEN SysStartTime ELSE SysEndTime END DESC"
        )

    if d == "postgresql":
        return (
            f"SELECT * FROM ("
            f'SELECT *, NOW()::timestamp AS "SysStartTime", TIMESTAMP \'9999-12-31 23:59:59\' AS "SysEndTime" FROM {q_tbl} WHERE {q_pk} = {val_sql} '
            f"UNION ALL "
            f"SELECT * FROM {q_hist} WHERE {q_pk} = {val_sql}"
            f') AS _aidb_row_hist ORDER BY "SysEndTime" DESC'
        )

    if d == "mysql":
        return (
            f"SELECT * FROM ("
            f"SELECT t.*, CURRENT_TIMESTAMP AS `SysStartTime`, TIMESTAMP('9999-12-31 23:59:59') AS `SysEndTime` FROM {q_tbl} t WHERE {q_pk} = {val_sql} "
            f"UNION ALL "
            f"SELECT * FROM {q_hist} WHERE {q_pk} = {val_sql}"
            f") AS _aidb_row_hist ORDER BY `SysEndTime` DESC"
        )

    if d == "oracle":
        return (
            f"SELECT * FROM ("
            f'SELECT t.*, CAST(SYSTIMESTAMP AS TIMESTAMP) AS "SysStartTime", TIMESTAMP \'9999-12-31 23:59:59\' AS "SysEndTime" FROM {q_tbl} t WHERE {q_pk} = {val_sql} '
            f"UNION ALL "
            f"SELECT * FROM {q_hist} WHERE {q_pk} = {val_sql}"
            f') ORDER BY "SysEndTime" DESC'
        )

    if d == "firebird":
        return (
            f"SELECT * FROM ("
            f'SELECT t.*, CURRENT_TIMESTAMP AS "SysStartTime", TIMESTAMP \'9999-12-31 23:59:59\' AS "SysEndTime" FROM {q_tbl} t WHERE {q_pk} = {val_sql} '
            f"UNION ALL "
            f"SELECT * FROM {q_hist} WHERE {q_pk} = {val_sql}"
            f') ORDER BY "SysEndTime" DESC'
        )

    return f"SELECT * FROM {q_tbl} WHERE {q_pk} = {val_sql}"


def build_restore_sql(table_name: str, pk_col: str, pk_val, row_data: Dict, dialect: str) -> str:
    """
    Secilen gecmis satir versiyonunu lehceye uygun UPDATE sorgusuyla geri yukleme SQL'i uretir.
    """
    d = (dialect or "mssql").lower()
    q_tbl = quote_id(table_name, d)
    q_pk = quote_id(pk_col, d)

    set_clauses = []
    for k, v in row_data.items():
        if k.upper() in ("SYSSTARTTIME", "SYSENDTIME") or k.lower() == pk_col.lower():
            continue
        q_col = quote_id(k, d)
        if v is None:
            set_clauses.append(f"{q_col} = NULL")
        elif isinstance(v, (int, float)) and not isinstance(v, bool):
            set_clauses.append(f"{q_col} = {v}")
        else:
            val_str = str(v).replace("'", "''")
            set_clauses.append(f"{q_col} = '{val_str}'")

    pk_sql = _format_pk_literal(pk_val)
    return f"UPDATE {q_tbl} SET {', '.join(set_clauses)} WHERE {q_pk} = {pk_sql}"


def is_missing_history_error(err_str: str) -> bool:
    raw = (err_str or "").lower()
    return any(
        k in raw
        for k in (
            "not a system-versioned table",
            "13544",
            "does not exist",
            "doesn't exist",
            "ora-00942",
            "table unknown",
            "invalid object name",
            "no such table",
        )
    )
