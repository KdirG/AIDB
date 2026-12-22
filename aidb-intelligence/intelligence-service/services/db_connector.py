import os
import re
import threading
import urllib.parse
from urllib.parse import quote_plus, unquote
import pandas as pd
from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool

ENGINE_CACHE = {}
engine_cache = ENGINE_CACHE
engine_lock = threading.Lock()


def classify_sql(sql):
    sql_upper = sql.strip().upper()
    # DML: Veri değiştirme
    if any(w in sql_upper for w in ["DELETE ", "UPDATE ", "INSERT ", "TRUNCATE ", "MERGE "]):
        return "DML"
    # DDL: Yapı değiştirme
    if any(w in sql_upper for w in ["DROP ", "CREATE ", "ALTER ", "RENAME "]):
        return "DDL"
    # EXEC: Saklı yordamlar (Genelde DML/DDL etkisi olabilir)
    if sql_upper.startswith("EXEC") or "SP_RENAME" in sql_upper:
        return "DDL"
    # DQL: Okuma
    if sql_upper.startswith("SELECT") or sql_upper.startswith("WITH"):
        return "DQL"
    return "UNKNOWN"


def detect_db_dialect(engine=None, data=None) -> str:
    """Engine veya payload üzerinden veritabanı lehçesini (mssql/postgresql/mysql/oracle/firebird) tespit eder."""
    if engine is not None:
        name = getattr(getattr(engine, "dialect", None), "name", "") or ""
        name = name.lower()
        if "postgres" in name:
            return "postgresql"
        if "mysql" in name:
            return "mysql"
        if "oracle" in name:
            return "oracle"
        if "firebird" in name:
            return "firebird"
        if "mssql" in name:
            return "mssql"
    if data:
        db_type = (data.get("dbType") or "").lower()
        conn_url = (data.get("connectionUrl") or "").lower()
        if "postgres" in db_type or "jdbc:postgresql:" in conn_url:
            return "postgresql"
        if "mysql" in db_type or "jdbc:mysql:" in conn_url:
            return "mysql"
        if "oracle" in db_type or "jdbc:oracle:" in conn_url:
            return "oracle"
        if "firebird" in db_type or "jdbc:firebirdsql:" in conn_url:
            return "firebird"
    return "mssql"


def quote_identifier(name: str, dialect: str) -> str:
    if dialect == "mysql":
        return f"`{name}`"
    if dialect in ("postgresql", "oracle", "firebird"):
        return f'"{name}"'
    return f"[{name}]"


def limit_preview_sql(table_name: str, dialect: str, limit: int = 100) -> str:
    q = quote_identifier(table_name, dialect)
    if dialect in ("postgresql", "mysql"):
        return f"SELECT * FROM {q} LIMIT {limit}"
    if dialect == "oracle":
        return f"SELECT * FROM {q} FETCH FIRST {limit} ROWS ONLY"
    if dialect == "firebird":
        return f"SELECT FIRST {limit} * FROM {q}"
    return f"SELECT TOP {limit} * FROM {q}"


def build_conn_str(data):
    """
    Java'dan gelen JDBC URL'ini Python SQLAlchemy formatına çevirir.
    MSSQL, PostgreSQL, MySQL ve Oracle desteklenir.
    """
    jdbc_url = data.get("connectionUrl", "") or ""
    db_type = (data.get("dbType") or "mssql").lower()
    database_name = data.get("databaseName", "") or ""

    # GÜVENLİK: Eğer hiçbir bağlantı parametresi yoksa (ör. EXECUTE_CONFIRMED adımında), halihazırdaki bağlantıyı (vanna.db_url) koru.
    if not jdbc_url and not database_name:
        return ""

    # 1. Senaryo: JDBC URL gelmişse
    if jdbc_url.startswith("jdbc:sqlserver://"):
        try:
            clean_url = jdbc_url.replace("jdbc:sqlserver://", "")
            main_parts = clean_url.split(';')
            server_host = main_parts[0]
            params = {}
            for p in main_parts[1:]:
                if '=' in p:
                    k, v = p.split('=', 1)
                    params[k.lower()] = v.strip()

            db_name = params.get("databasename", "") or "master"
            driver = quote_plus("ODBC Driver 17 for SQL Server")

            if params.get("integratedsecurity", "").lower() == "true":
                base_str = f"mssql+pyodbc://{server_host}/{db_name}?driver={driver}&trusted_connection=yes"
            else:
                user = params.get("user", "")
                pwd = quote_plus(params.get("password", ""))
                base_str = f"mssql+pyodbc://{user}:{pwd}@{server_host}/{db_name}?driver={driver}"

            if params.get("encrypt", "").lower() in ["true", "mandatory", "yes"]:
                base_str += "&Encrypt=yes"
            elif params.get("encrypt", "").lower() in ["false", "no"]:
                base_str += "&Encrypt=no"

            if params.get("trustservercertificate", "").lower() in ["true", "yes"]:
                base_str += "&TrustServerCertificate=yes"
            return base_str
        except Exception as e:
            print(f"[Worker] MSSQL JDBC Parsing Hatası: {e}")

    elif jdbc_url.startswith("jdbc:postgresql://"):
        try:
            from urllib.parse import urlparse, parse_qs
            parsed = urlparse(jdbc_url.replace("jdbc:", "", 1))
            qs = parse_qs(parsed.query)
            user = quote_plus(qs.get("user", [""])[0])
            pwd = quote_plus(qs.get("password", [""])[0])
            host = parsed.hostname or "localhost"
            port = parsed.port or 5432
            db_name = parsed.path.lstrip("/") or "postgres"
            return f"postgresql+psycopg2://{user}:{pwd}@{host}:{port}/{db_name}"
        except Exception as e:
            print(f"[Worker] PostgreSQL JDBC Parsing Hatası: {e}")

    elif jdbc_url.startswith("jdbc:mysql://"):
        try:
            from urllib.parse import urlparse, parse_qs
            parsed = urlparse(jdbc_url.replace("jdbc:", "", 1))
            qs = parse_qs(parsed.query)
            user = quote_plus(qs.get("user", [""])[0])
            pwd = quote_plus(qs.get("password", [""])[0])
            host = parsed.hostname or "localhost"
            port = parsed.port or 3306
            db_name = parsed.path.lstrip("/") or "mysql"
            return f"mysql+pymysql://{user}:{pwd}@{host}:{port}/{db_name}"
        except Exception as e:
            print(f"[Worker] MySQL JDBC Parsing Hatası: {e}")

    elif jdbc_url.startswith("jdbc:oracle:thin:@"):
        try:
            # Format: jdbc:oracle:thin:@host:port:sid  OR  jdbc:oracle:thin:@//host:port/service?user=...&password=...
            rest = jdbc_url.replace("jdbc:oracle:thin:@", "")
            user = quote_plus(data.get("username") or "")
            pwd = quote_plus(data.get("password") or "")
            if "?" in rest:
                host_part, query_part = rest.split("?", 1)
                from urllib.parse import parse_qs
                qs = parse_qs(query_part)
                if qs.get("user"):
                    user = quote_plus(qs["user"][0] or "")
                if qs.get("password"):
                    pwd = quote_plus(qs["password"][0] or "")
            else:
                host_part = rest
            host_part = host_part.lstrip("/")
            parts = host_part.replace("/", ":").split(":")
            host = parts[0] if len(parts) > 0 and parts[0] else "localhost"
            port = parts[1] if len(parts) > 1 and parts[1].isdigit() else "1521"
            service = parts[2] if len(parts) > 2 else (database_name or "ORCL")
            return f"oracle+oracledb://{user}:{pwd}@{host}:{port}/?service_name={service}"
        except Exception as e:
            print(f"[Worker] Oracle JDBC Parsing Hatası: {e}")

    elif jdbc_url.startswith("jdbc:firebirdsql://"):
        try:
            from urllib.parse import urlparse, parse_qs
            parsed = urlparse(jdbc_url.replace("jdbc:firebirdsql://", "http://", 1))
            qs = parse_qs(parsed.query)
            user = quote_plus((qs.get("user") or [data.get("username") or "SYSDBA"])[0] or "SYSDBA")
            pwd = quote_plus((qs.get("password") or [data.get("password") or "masterkey"])[0] or "masterkey")
            host = parsed.hostname or "localhost"
            port = parsed.port or 3050
            db_path = parsed.path.lstrip("/") or database_name or "employee"
            return f"firebird+firebirdsql://{user}:{pwd}@{host}:{port}/{db_path}"
        except Exception as e:
            print(f"[Worker] Firebird JDBC Parsing Hatası: {e}")

    # 2. Senaryo: Manuel Bilgiler (Yedek)
    server = data.get("serverName") or data.get("host") or "localhost"
    user = data.get("username", "") or ""
    pwd = data.get("password", "") or ""

    if "mssql" in db_type:
        database = database_name or "master"
        driver = quote_plus("ODBC Driver 17 for SQL Server")
        suffix = f"driver={driver}&TrustServerCertificate=yes"
        if not user.strip():
            return f"mssql+pyodbc://{server}/{database}?trusted_connection=yes&{suffix}"
        return f"mssql+pyodbc://{user}:{quote_plus(pwd)}@{server}/{database}?{suffix}"

    if "postgres" in db_type:
        database = database_name or "postgres"
        host_port = server if ":" in server else f"{server}:5432"
        return f"postgresql+psycopg2://{quote_plus(user)}:{quote_plus(pwd)}@{host_port}/{database}"

    if "mysql" in db_type:
        database = database_name or "mysql"
        host_port = server if ":" in server else f"{server}:3306"
        return f"mysql+pymysql://{quote_plus(user)}:{quote_plus(pwd)}@{host_port}/{database}"

    if "oracle" in db_type:
        service = database_name or "ORCL"
        host_port = server if ":" in server else f"{server}:1521"
        return f"oracle+oracledb://{quote_plus(user)}:{quote_plus(pwd)}@{host_port}/?service_name={service}"

    if "firebird" in db_type:
        db_path = (database_name or "employee").lstrip("/")
        host_port = server if ":" in server else f"{server}:3050"
        fb_user = user or "SYSDBA"
        fb_pwd = pwd or "masterkey"
        return f"firebird+firebirdsql://{quote_plus(fb_user)}:{quote_plus(fb_pwd)}@{host_port}/{db_path}"

    return ""

SCHEMA_CACHE = {}
SCHEMA_CACHE_TTL_SECONDS = 300  # 5 dakika
HYBRID_RAG_TABLE_THRESHOLD = 25

ENGINE_CACHE = {}
engine_lock = threading.Lock()
schema_lock = threading.Lock()
translator_lock = threading.Lock()

def get_or_create_engine(conn_str: str, vanna_agent=None, create_engine_fn=None):
    if not conn_str:
        return None
    engine_factory = create_engine_fn or create_engine
    with engine_lock:
        eng = ENGINE_CACHE.get(conn_str)
        if eng is not None:
            if vanna_agent is not None:
                vanna_agent.engine = eng
                vanna_agent.db_url = conn_str
            return eng
        print(f"[Worker] Bağlantı Hazırlanıyor: {conn_str}")
        conn_lower = conn_str.lower()
        is_oracle = conn_lower.startswith("oracle")
        is_firebird = conn_lower.startswith("firebird")
        is_mssql = conn_lower.startswith("mssql")
        if is_oracle or is_firebird:
            eng = engine_factory(conn_str)
        elif is_mssql:
            eng = engine_factory(conn_str, isolation_level="AUTOCOMMIT", connect_args={"timeout": 10})
        else:
            eng = engine_factory(conn_str, isolation_level="AUTOCOMMIT")
        ping_sql = "SELECT 1 FROM DUAL" if is_oracle else ("SELECT 1 FROM RDB$DATABASE" if is_firebird else "SELECT 1")
        try:
            with eng.connect() as conn:
                conn.execute(text(ping_sql))
        except Exception as first_err:
            # Kayıtlı MSSQL profillerinde localhost:1433 TCP kapalıysa Shared Memory / Named Pipes (portsız localhost) dene
            if is_mssql and "localhost:1433" in conn_str.lower():
                fallback_str = re.sub(r"localhost:1433", "localhost", conn_str, flags=re.IGNORECASE)
                print(f"[Worker] localhost:1433 bağlanamadı, portsız localhost ile tekrar deneniyor...")
                eng = engine_factory(fallback_str, isolation_level="AUTOCOMMIT", connect_args={"timeout": 10})
                with eng.connect() as conn:
                    conn.execute(text(ping_sql))
            else:
                raise first_err
        ENGINE_CACHE[conn_str] = eng
        if vanna_agent is not None:
            vanna_agent.engine = eng
            vanna_agent.db_url = conn_str
        return eng

def run_sql_with_engine(engine, sql: str) -> pd.DataFrame:
    sql_upper = sql.strip().upper()
    if not (sql_upper.startswith("SELECT") or sql_upper.startswith("WITH")):
        with engine.begin() as conn:
            conn.execute(text(sql))
        return pd.DataFrame()
    return pd.read_sql(sql, engine)


def format_user_friendly_db_error(err_str: str, language: str = "tr") -> str:
    """Ham SQLAlchemy/pyodbc veritabanı hatalarını kullanıcı dostu mesaja çevirir."""
    is_en = (language or "tr").lower() == "en"
    raw = str(err_str or "")

    # 0. Bağlantı & Kimlik Doğrulama Hataları (MSSQL / PostgreSQL / MySQL / Oracle)
    raw_lower = raw.lower()
    if any(k in raw_lower for k in [
        "password authentication failed",
        "login failed for user",
        "access denied for user",
        "ora-01017",
        "your user name and password are not defined",
    ]):
        return (
            "Invalid username or password. Please check your credentials."
            if is_en
            else "Kullanıcı adı veya şifre hatalı. Lütfen giriş bilgilerinizi kontrol edin."
        )

    if any(k in raw_lower for k in [
        "does not exist" if "database " in raw_lower else "__never__",
        "cannot open database",
        "unknown database",
        "ora-12514",
        "ora-12505",
    ]):
        return (
            "The specified database could not be found. Please check the database name."
            if is_en
            else "Belirtilen veritabanı bulunamadı. Veritabanı adını (Oracle için Service Name) kontrol edin."
        )

    if "no module named" in raw_lower and any(m in raw_lower for m in ["psycopg2", "pymysql", "oracledb", "pyodbc", "firebirdsql", "sqlalchemy_firebird"]):
        return (
            "Required database driver is not installed. Use the 'Download & Install Driver' button above."
            if is_en
            else "Bu veritabanı için gerekli sürücü kurulu değil. Yukarıdaki 'Sürücüyü İndir ve Kur' butonunu kullanabilirsiniz."
        )

    if any(k in raw_lower for k in [
        "connection refused",
        "could not connect to server",
        "can't connect to mysql server",
        "tcp provider",
        "named pipes provider",
        "dpy-6005",
        "ora-12541",
        "getaddrinfo failed",
        "name or service not known",
        "etkin olarak reddetti",
    ]):
        return (
            "Could not reach the database server. Please check the host, port, and ensure the server is running."
            if is_en
            else "Veritabanı sunucusuna ulaşılamadı. Sunucu adresini, port bilgisini ve servisin açık olduğunu kontrol edin."
        )

    if "timed out" in raw_lower or "timeout expired" in raw_lower:
        return (
            "Connection timed out. Please check the server address or network."
            if is_en
            else "Bağlantı zaman aşımına uğradı. Sunucu adresini veya ağ bağlantınızı kontrol edin."
        )

    # 1. Geçersiz / Bulunamayan Sütun (MSSQL 207 / PostgreSQL / MySQL / Oracle ORA-00904 / Firebird)
    col_match = (
        re.search(r"Invalid column name '([^']+)'", raw, re.IGNORECASE)
        or re.search(r'column "([^"]+)" does not exist', raw, re.IGNORECASE)
        or re.search(r"Unknown column '([^']+)'", raw, re.IGNORECASE)
        or re.search(r'ORA-00904:\s*(?:"[^"]+"\.)?"?([^":\s]+)"?:\s*invalid identifier', raw, re.IGNORECASE)
        or re.search(r"Column unknown\s+([A-Za-z0-9_]+)", raw, re.IGNORECASE)
    )
    if col_match:
        col_name = col_match.group(1)
        if is_en:
            return (
                f"⚠️ There is no column named '{col_name}' in the connected database. "
                "This information may not exist in the current schema."
            )
        return (
            f"⚠️ Veritabanında '{col_name}' adında bir sütun bulunamadı. "
            "Sorduğunuz bilgi bağlı veritabanındaki tablolarda yer almıyor olabilir."
        )

    # 2. Geçersiz / Bulunamayan Tablo (MSSQL 208 / PostgreSQL / MySQL / Oracle ORA-00942)
    tbl_match = (
        re.search(r"Invalid object name '([^']+)'", raw, re.IGNORECASE)
        or re.search(r'relation "([^"]+)" does not exist', raw, re.IGNORECASE)
        or re.search(r"Table '([^']+)' doesn't exist", raw, re.IGNORECASE)
    )
    if tbl_match:
        tbl_name = tbl_match.group(1)
        if is_en:
            return f"⚠️ There is no table named '{tbl_name}' in the connected database."
        return f"⚠️ Veritabanında '{tbl_name}' adında bir tablo bulunamadı."
    if "ORA-00942" in raw.upper():
        if is_en:
            return "⚠️ The queried table or view does not exist in the connected Oracle database."
        return "⚠️ Sorgulanan tablo veya görünüm bağlı Oracle veritabanında bulunamadı."

    # 3. SQL Sözdizimi Hatası (MSSQL 102)
    syn_match = re.search(r"Incorrect syntax near '([^']+)'", raw, re.IGNORECASE)
    if syn_match:
        near_tok = syn_match.group(1)
        if is_en:
            return f" SQL syntax error near '{near_tok}'. Please rephrase your question and try again."
        return f" Üretilen SQL sorgusunda '{near_tok}' yakınında sözdizimi hatası oluştu. Lütfen sorunuzu daha açık ifade ederek tekrar deneyin."

    # 4. SQLAlchemy [SQL: ...] ve (Background on this error...) gürültüsünü temizle
    cleaned = re.sub(r"\[SQL:.*?\]", "", raw, flags=re.DOTALL)
    cleaned = re.sub(r"\(Background on this error at:.*?\)", "", cleaned, flags=re.DOTALL).strip()
    return cleaned or raw


def clean_sql(sql_to_run):
    if not sql_to_run: return ""
    sql_to_run = re.sub(r'```sql|```', '', sql_to_run, flags=re.IGNORECASE)
    sql_to_run = sql_to_run.strip().strip(';')
    return sql_to_run

def extract_dml_info(sql):
    """
    Sorgudan tablo adını ve WHERE koşulunu ayıklar.
    Unicode (Türkçe karakter vb.) destekli.
    """
    sql_clean = sql.strip().replace('\n', ' ')
    table_name = None
    where_clause = ""
    
    # UPDATE [Table] / "Table" / `Table` SET ...
    match_update = re.search(r'UPDATE\s+(?:[\["`]?([\w\u00C0-\u017F]+)[\]"`]?)\s+SET', sql_clean, re.IGNORECASE | re.UNICODE)
    if match_update: 
        table_name = match_update.group(1)
        
    # DELETE FROM [Table] / "Table" / `Table` ...
    elif re.search(r'DELETE\s+FROM\s+(?:[\["`]?([\w\u00C0-\u017F]+)[\]"`]?)', sql_clean, re.IGNORECASE | re.UNICODE):
        match_delete = re.search(r'DELETE\s+FROM\s+(?:[\["`]?([\w\u00C0-\u017F]+)[\]"`]?)', sql_clean, re.IGNORECASE | re.UNICODE)
        if match_delete: table_name = match_delete.group(1)
        
    # WHERE kısmını yakala
    where_match = re.search(r'\s+(WHERE\s+.*)', sql_clean, re.IGNORECASE)
    if where_match:
        where_clause = where_match.group(1)
        
    return table_name, where_clause

