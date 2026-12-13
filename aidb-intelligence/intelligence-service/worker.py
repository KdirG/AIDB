import os
import sys
import importlib.util
import subprocess
import redis
import json
import re
import time
import threading
from concurrent.futures import ThreadPoolExecutor
import pandas as pd
import datetime
import traceback
import plotly.utils
import plotly.express as px
import random
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.pool import NullPool
from urllib.parse import quote_plus, unquote

def generate_chart_logic(df, query):
    if df is None or df.empty:
        return None
    try:
        num_cols = df.select_dtypes(include=['number']).columns.tolist()
        cat_cols = df.select_dtypes(exclude=['number']).columns.tolist()
        
        if len(num_cols) > 0 and len(cat_cols) > 0:
            fig = px.bar(df, x=cat_cols[0], y=num_cols[0], title="Sonuç Grafiği")
            return json.loads(fig.to_json())
        elif len(num_cols) >= 2:
            fig = px.scatter(df, x=num_cols[0], y=num_cols[1], title="Sonuç Grafiği")
            return json.loads(fig.to_json())
        elif len(num_cols) == 1:
            fig = px.line(df, y=num_cols[0], title="Sonuç Grafiği")
            return json.loads(fig.to_json())
    except Exception as e:
        print(f"[Chart Error] {e}")
    return None


# Ajanlarımız
from agents.translator import TranslatorAgent
from agents.vanna_agent import vn as vanna 
from agents.refiner import RefinerAgent

# --- AYARLAR ---
r = redis.Redis(
    host=os.environ.get("REDIS_HOST", "localhost"),
    port=int(os.environ.get("REDIS_PORT", "6379")),
    db=0,
    decode_responses=True,
)
REQUEST_CHANNEL = "aidb_prompt_queue"
RESPONSE_CHANNEL = "aidb_response_queue"
CANCEL_CHANNEL = "aidb_cancel_queue"

cancelled_requests = set()
cancel_lock = threading.Lock()

def is_request_cancelled(request_id):
    if not request_id:
        return False
    with cancel_lock:
        if request_id in cancelled_requests:
            return True
    try:
        if r.exists(f"aidb_cancel:{request_id}"):
            with cancel_lock:
                cancelled_requests.add(request_id)
            return True
    except Exception:
        pass
    return False

def _listen_cancellations():
    try:
        pubsub = r.pubsub()
        pubsub.subscribe(CANCEL_CHANNEL)
        for msg in pubsub.listen():
            if msg['type'] == 'message':
                req_id = str(msg['data']).strip()
                if req_id:
                    with cancel_lock:
                        cancelled_requests.add(req_id)
                    print(f"[Worker] İptal sinyali alındı (Pub/Sub): {req_id}")
    except Exception as e:
        print(f"[Worker] İptal dinleyici hatası: {e}")

translator = TranslatorAgent()
refiner = RefinerAgent()

ANSWERS_POOL = [
    "İstediğiniz verileri analiz ettim, sonuçlar aşağıda listelenmiştir.",
    "Sorgu başarıyla tamamlandı, ilgili kayıtları hazırladım.",
    "Veritabanı tarandı ve aradığınız bilgilere ulaşıldı.",
    "Analiz sonuçları hazır; detayları aşağıda inceleyebilirsiniz.",
    "Verileriniz başarıyla çekildi, raporunuzu hazırladım."
]

ANSWERS_POOL_EN = [
    "I analyzed the requested data; the results are listed below.",
    "The query completed successfully and the matching records are ready.",
    "The database was scanned and the requested information was retrieved.",
    "Analysis results are ready; you can review the details below.",
    "Your data was fetched successfully and the report has been prepared."
]

SUCCESS_ANSWERS = [
    "İşlem başarıyla tamamlandı, veritabanı güncellendi.",
    "İstediğiniz değişiklik uygulandı, her şey yolunda!",
    "Tablo/Sütun operasyonu başarıyla sonuçlandı.",
    "Hedef operasyon onaylandı ve veritabanına işlendi.",
    "Değişiklikler kalıcı hale getirildi, işlem başarılı."
]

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

DRIVER_PACKAGES = {
    "mssql": {"module": "pyodbc", "pip": "pyodbc", "label": "Microsoft SQL Server (pyodbc)"},
    "postgresql": {"module": "psycopg2", "pip": "psycopg2-binary", "label": "PostgreSQL (psycopg2-binary)"},
    "mysql": {"module": "pymysql", "pip": "pymysql", "label": "MySQL (pymysql)"},
    "oracle": {"module": "oracledb", "pip": "oracledb", "label": "Oracle (oracledb)"},
    "firebird": {
        "module": "firebirdsql",
        "extra_modules": ["sqlalchemy_firebird"],
        "pip": "firebirdsql",
        "extra_pip": ["sqlalchemy-firebird"],
        "label": "Firebird (firebirdsql)",
    },
}


def get_driver_status() -> dict:
    """Kurulu Python veritabanı sürücülerinin durumunu kontrol eder."""
    drivers = {}
    for db_key, info in DRIVER_PACKAGES.items():
        mods = [info["module"]] + info.get("extra_modules", [])
        installed = all(importlib.util.find_spec(m) is not None for m in mods)
        drivers[db_key] = {
            "installed": installed,
            "package": info["pip"],
            "label": info["label"],
        }
    return drivers


def _select_pypi_wheel(pkg_name: str):
    """PyPI JSON API üzerinden mevcut platforma uygun wheel URL ve boyutunu bulur."""
    import urllib.request
    import platform
    url = f"https://pypi.org/pypi/{pkg_name}/json"
    req = urllib.request.Request(url, headers={"User-Agent": "AIDB-DriverInstaller/1.0"})
    with urllib.request.urlopen(req, timeout=8) as resp:
        meta = json.loads(resp.read().decode("utf-8"))
    urls = meta.get("urls", [])
    py_ver = f"cp{sys.version_info.major}{sys.version_info.minor}"
    is_win = platform.system().lower() == "windows"
    is_64 = platform.machine().lower() in ("amd64", "x86_64")

    # 1. Tam platform + Python sürümü eşleşen wheel (ör. cp311-win_amd64)
    for item in urls:
        fn = item.get("filename", "")
        if fn.endswith(".whl") and py_ver in fn:
            if (is_win and is_64 and "win_amd64" in fn) or (not is_win and "manylinux" in fn):
                return item.get("url"), int(item.get("size") or 0), fn
    # 2. Pure Python wheel (py3-none-any)
    for item in urls:
        fn = item.get("filename", "")
        if fn.endswith("py3-none-any.whl") or fn.endswith("none-any.whl"):
            return item.get("url"), int(item.get("size") or 0), fn
    return None, 0, None


def install_db_driver(db_type: str, progress_callback=None) -> dict:
    """Seçilen veritabanı için gerekli Python sürücüsünü canlı ilerleme ile indirip pip ile kurar."""
    key = (db_type or "").lower().strip()
    info = DRIVER_PACKAGES.get(key)
    if not info:
        return {"success": False, "message": f"Desteklenmeyen veritabanı tipi: {db_type}"}
    if importlib.util.find_spec(info["module"]) is not None:
        return {"success": True, "package": info["pip"], "message": f"{info['label']} zaten kurulu."}

    import tempfile
    import urllib.request

    pkg = info["pip"]
    downloaded_whl = None
    tmp_dir = None

    try:
        if progress_callback:
            progress_callback({"phase": "resolving", "percent": 0, "downloadedBytes": 0, "totalBytes": 0, "package": pkg})

        try:
            whl_url, total_bytes, whl_name = _select_pypi_wheel(pkg)
        except Exception:
            whl_url, total_bytes, whl_name = None, 0, None

        if whl_url and whl_name:
            tmp_dir = tempfile.mkdtemp(prefix="aidb_drv_")
            downloaded_whl = os.path.join(tmp_dir, whl_name)
            req = urllib.request.Request(whl_url, headers={"User-Agent": "AIDB-DriverInstaller/1.0"})
            with urllib.request.urlopen(req, timeout=60) as resp, open(downloaded_whl, "wb") as out_f:
                if not total_bytes:
                    total_bytes = int(resp.headers.get("Content-Length") or 0)
                downloaded = 0
                last_emit = 0.0
                while True:
                    chunk = resp.read(32768)
                    if not chunk:
                        break
                    out_f.write(chunk)
                    downloaded += len(chunk)
                    now = time.time()
                    if progress_callback and (now - last_emit >= 0.15 or (total_bytes and downloaded >= total_bytes)):
                        pct = int((downloaded / total_bytes) * 100) if total_bytes > 0 else 0
                        progress_callback({
                            "phase": "downloading",
                            "percent": min(pct, 100),
                            "downloadedBytes": downloaded,
                            "totalBytes": total_bytes,
                            "package": pkg,
                        })
                        last_emit = now

        if progress_callback:
            progress_callback({
                "phase": "installing",
                "percent": 100,
                "downloadedBytes": total_bytes,
                "totalBytes": total_bytes,
                "package": pkg,
            })

        target_install = downloaded_whl if downloaded_whl else pkg
        extra_pip = info.get("extra_pip", [])
        proc = subprocess.run(
            [sys.executable, "-m", "pip", "install", target_install, *extra_pip],
            capture_output=True,
            text=True,
            timeout=180,
        )
        if proc.returncode == 0:
            importlib.invalidate_caches()
            return {"success": True, "package": pkg, "message": f"{info['label']} başarıyla kuruldu."}
        err_tail = (proc.stderr or proc.stdout or "").strip()[-400:]
        return {"success": False, "package": pkg, "message": f"Kurulum başarısız ({pkg}): {err_tail}"}
    except Exception as ex:
        return {"success": False, "package": pkg, "message": f"Kurulum hatası: {str(ex)}"}
    finally:
        if tmp_dir and os.path.isdir(tmp_dir):
            try:
                import shutil
                shutil.rmtree(tmp_dir, ignore_errors=True)
            except Exception:
                pass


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
        suffix = f"&driver={driver}&TrustServerCertificate=yes"
        if not user.strip():
            return f"mssql+pyodbc://{server}/{database}?trusted_connection=yes{suffix}"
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

def get_or_create_engine(conn_str: str):
    if not conn_str:
        return None
    with engine_lock:
        eng = ENGINE_CACHE.get(conn_str)
        if eng is not None:
            vanna.engine = eng
            vanna.db_url = conn_str
            return eng
        print(f"[Worker] Bağlantı Hazırlanıyor: {conn_str}")
        conn_lower = conn_str.lower()
        is_oracle = conn_lower.startswith("oracle")
        is_firebird = conn_lower.startswith("firebird")
        if is_oracle or is_firebird:
            eng = create_engine(conn_str)
        else:
            eng = create_engine(conn_str, isolation_level="AUTOCOMMIT")
        ping_sql = "SELECT 1 FROM DUAL" if is_oracle else ("SELECT 1 FROM RDB$DATABASE" if is_firebird else "SELECT 1")
        with eng.connect() as conn:
            conn.execute(text(ping_sql))
        ENGINE_CACHE[conn_str] = eng
        vanna.engine = eng
        vanna.db_url = conn_str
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


def _build_table_catalog(engine):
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


def get_schema_meta(engine, user_query: str = "", db_url: str = None):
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
        if len(all_table_names) <= HYBRID_RAG_TABLE_THRESHOLD or not user_query:
            meta = "### DATABASE SCHEMA & RELATIONSHIPS:\n"
            for info in tables_info.values():
                meta += info["summary"] + "\n"
            return meta

        # Buyuk veritabanlari (> 25 tablo): ChromaDB RAG + 1-hop FK komsulugu + Tum tablo listesi
        vanna.index_schema_summaries(cache_key, tables_info)
        related_docs = vanna.retrieve_relevant_tables(user_query, n_results=10)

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
            selected_tables = set(all_table_names[:HYBRID_RAG_TABLE_THRESHOLD])

        meta = f"### ALL TABLE NAMES ({len(all_table_names)}): {all_table_names}\n"
        meta += "### RELEVANT DATABASE SCHEMA & RELATIONSHIPS:\n"
        for t in all_table_names:
            if t in selected_tables:
                meta += tables_info[t]["summary"] + "\n"
        return meta
    except Exception as e:
        return f"Schema Error: {str(e)}"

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

def handle_request(message):
    try:
        raw_payload = json.loads(message['data'])
        request_type = raw_payload.get("type", "QUERY")
        request_id = raw_payload.get("requestId")

        if is_request_cancelled(request_id):
            print(f"[Worker] İstek başlamadan iptal edildi, atlanıyor: {request_id}")
            return
        user_prompt = raw_payload.get("rawPrompt") or raw_payload.get("prompt") or ""
        confirmed_sql = raw_payload.get("generatedSql", "")
        
        # ✨ Java'dan gelen canModify (DML) yetkisini al ✨
        user_can_modify = raw_payload.get("allowDdl", False)

        final_response = {
            "requestId": request_id, "status": "PENDING", "type": request_type,
            "sqlType": "UNKNOWN", "rawPrompt": user_prompt, "generatedSql": confirmed_sql,
            "resultData": [], "chart": None, "answer": "", "errorMessage": ""
        }

        # 0. SÜRÜCÜ DURUMU KONTROLÜ & TEK TIKLA KURULUM (DB Bağlantısı gerektirmez)
        if request_type == "DRIVER_STATUS":
            time.sleep(0.3)
            drivers = get_driver_status()
            final_response.update({
                "status": "SUCCESS",
                "resultData": [drivers],
                "answer": "Driver status checked."
            })
            r.publish(RESPONSE_CHANNEL, json.dumps(final_response, default=str))
            return

        if request_type == "INSTALL_DRIVER":
            time.sleep(0.3)
            target_db_type = raw_payload.get("dbType", "")

            def _emit_progress(prog: dict):
                r.publish(RESPONSE_CHANNEL, json.dumps({
                    "requestId": request_id,
                    "status": "PROGRESS",
                    "type": "INSTALL_DRIVER",
                    "resultData": [prog],
                }, default=str))

            res = install_db_driver(target_db_type, progress_callback=_emit_progress)
            drivers = get_driver_status()
            final_response.update({
                "status": "SUCCESS" if res.get("success") else "ERROR",
                "resultData": [drivers],
                "answer": res.get("message", ""),
                "errorMessage": "" if res.get("success") else res.get("message", "")
            })
            r.publish(RESPONSE_CHANNEL, json.dumps(final_response, default=str))
            return

        # ✨ KRİTİK: Thread-safe Bağlantı Çözümü ✨
        new_conn_str = build_conn_str(raw_payload)
        try:
            target_engine = get_or_create_engine(new_conn_str) if new_conn_str else vanna.engine
        except Exception as conn_err:
            if request_type == "CONNECT":
                time.sleep(0.5)
                req_lang = (raw_payload.get("language") or "tr").lower()
                final_response["status"] = "ERROR"
                final_response["errorMessage"] = format_user_friendly_db_error(str(conn_err), req_lang)
                r.publish(RESPONSE_CHANNEL, json.dumps(final_response, default=str))
                return
            raise conn_err
        target_url = new_conn_str or getattr(vanna, 'db_url', None)

        # 1. CONNECT İŞLEMİ
        if request_type == "CONNECT":
            # Frontend'in SSE bağlantısını kurabilmesi için çok kısa bir süre bekle (Race condition önlemi)
            time.sleep(1.0)
            
            # Test amaçlı bağlandıysek sadece engine oluşmuş mu diye bakıyoruz
            if not target_engine:
                final_response["status"] = "ERROR"
                final_response["errorMessage"] = "Gerçek bağlantı kurulamadı (ODBC/TCP Hatası veya Sunucu Yanıt Vermedi)."
            else:
                # Baglanti aninda semayi (ve >25 tabloysa ChromaDB'yi) onbellege al
                get_schema_meta(target_engine, db_url=target_url)
                cache_key = target_url or str(getattr(target_engine, 'url', 'default'))
                with schema_lock:
                    cached_tables = (SCHEMA_CACHE.get(cache_key) or {}).get("tables_info") or {}
                suggestions = generate_schema_suggestions(cached_tables)
                final_response["status"] = "SUCCESS"
                final_response["resultData"] = suggestions
                final_response["answer"] = "✅ Veritabanı profili hazır ve teste bağlandı."
            r.publish(RESPONSE_CHANNEL, json.dumps(final_response, default=str))
            return

        # 2. ONAYLANMIŞ SORGULAR
        elif request_type == "EXECUTE_CONFIRMED":
            if not target_url or not target_engine:
                final_response.update({"status": "ERROR", "errorMessage": " Bağlantı koptu. Lütfen veritabanını tekrar seçip işlemi yeniden deneyin."})
                r.publish(RESPONSE_CHANNEL, json.dumps(final_response, default=str))
                return

            print(f"[Worker] EXECUTE_CONFIRMED alındı. DB URL: {target_url}")
            print(f"[Worker] Çalıştırılacak Onaylı SQL: {confirmed_sql}")
            try:
                sql_type = classify_sql(confirmed_sql)
                dialect = detect_db_dialect(target_engine, raw_payload)
                table_name = None
                # ✨ OTOMATİK TEMPORAL TABLE YAPILANDIRMASI (Yalnızca MSSQL) ✨
                if sql_type == "DML":
                    table_name, _ = extract_dml_info(confirmed_sql)
                    if table_name and dialect == "mssql":
                        try:
                            print(f"[Worker-DEBUG] DML Tablo bulundu: {table_name}. Temporal kontrolü için bağlantı açılıyor...")
                            with target_engine.begin() as conn:
                                # Tablo temporal mı kontrol et
                                check_temporal_sql = f"SELECT temporal_type FROM sys.tables WHERE object_id = OBJECT_ID('{table_name}')"
                                print(f"[Worker-DEBUG] Temporal sorgusu çalıştırılıyor: {check_temporal_sql}")
                                result = conn.execute(text(check_temporal_sql)).scalar()
                                print(f"[Worker-DEBUG] Temporal durumu: {result}")
                                
                                if result == 0: # 0 = NON_TEMPORAL_TABLE
                                    print(f"[Worker] Tablo temporal değil. Otomatik dönüştürülüyor: {table_name}")
                                    conn.execute(text(f"ALTER TABLE [{table_name}] ADD SysStartTime DATETIME2 GENERATED ALWAYS AS ROW START HIDDEN NOT NULL DEFAULT SYSUTCDATETIME(), SysEndTime DATETIME2 GENERATED ALWAYS AS ROW END HIDDEN NOT NULL DEFAULT CONVERT(DATETIME2, '9999-12-31 23:59:59.9999999'), PERIOD FOR SYSTEM_TIME (SysStartTime, SysEndTime);"))
                                    conn.execute(text(f"ALTER TABLE [{table_name}] SET (SYSTEM_VERSIONING = ON (HISTORY_TABLE = dbo.[{table_name}_History]));"))
                                    print(f"[Worker] {table_name} başarıyla temporal yapıldı.")
                        except Exception as temp_err:
                            print(f"[Worker] Otomatik Temporal yapılandırma hatası: {temp_err}")
                
                start_exec = time.time()
                
                # SQLAlchemy ile DML işlemlerini açıkça Commit etmemiz lazım, yoksa pandas kilitler (Deadlock)
                if sql_type == "DML":
                    print("[Worker-DEBUG] DML işlemi çalıştırılıyor (auto-commit block)...")
                    with target_engine.begin() as conn:
                        conn.execute(text(confirmed_sql))
                    print("[Worker-DEBUG] DML işlemi başarıyla tamamlandı ve Commit edildi.")
                    df = None
                else:
                    print("[Worker-DEBUG] SELECT sorgusu çalıştırılıyor...")
                    df = run_sql_with_engine(target_engine, confirmed_sql)
                    print("[Worker-DEBUG] SELECT işlemi tamamlandı.")
                    
                exec_duration = int((time.time() - start_exec) * 1000)
                
                # ✨ OTOMATİK VERİ LİSTELEME (DML SONRASI) ✨
                if sql_type == "DML" and table_name:
                    try:
                        preview_sql = limit_preview_sql(table_name, dialect, 100)
                        print(f"[Worker-DEBUG] Güncel veriler çekiliyor: {preview_sql}")
                        df = run_sql_with_engine(target_engine, preview_sql)
                        for col in df.select_dtypes(include=['datetime64', 'datetime', 'datetimetz']).columns:
                            df[col] = df[col].dt.strftime('%Y-%m-%d %H:%M:%S')
                        print("[Worker-DEBUG] Güncel veriler başarıyla çekildi.")
                    except Exception as show_err:
                        print(f"[Worker] Otomatik tablo getirme hatası: {show_err}")

                final_response.update({
                    "status": "SUCCESS", 
                    "answer": random.choice(SUCCESS_ANSWERS) + " İşlem sonrası güncel kayıtlar aşağıda listelenmiştir.",
                    "resultData": df.to_dict(orient="records") if df is not None and not df.empty else [],
                    "generatedSql": confirmed_sql,
                    "sqlType": classify_sql(confirmed_sql),
                    "executionTime": exec_duration
                })
            except Exception as e:
                print(f"[Worker] Onaylı SQL çalıştırılırken HATA: {e}")
                req_lang = (raw_payload.get("language") or "tr").lower()
                final_response.update({"status": "ERROR", "errorMessage": format_user_friendly_db_error(str(e), req_lang)})
            r.publish(RESPONSE_CHANNEL, json.dumps(final_response, default=str))
            return

        # 3. GEÇMİŞ BİLGİSİ (TEMPORAL TABLE)
        elif request_type == "HISTORY_QUERY":
            if not target_engine:
                final_response.update({"status": "ERROR", "errorMessage": "Veritabanı bağlantısı kurulamadı."})
                r.publish(RESPONSE_CHANNEL, json.dumps(final_response, default=str))
                return

            dialect = detect_db_dialect(target_engine, raw_payload)
            if dialect != "mssql":
                final_response.update({
                    "status": "ERROR",
                    "errorMessage": f"⚠️ Satır bazlı Temporal Geçmiş yalnızca Microsoft SQL Server veritabanlarında desteklenmektedir (Aktif veritabanı: {dialect.upper()})."
                })
                r.publish(RESPONSE_CHANNEL, json.dumps(final_response, default=str))
                return
            
            row_data = raw_payload.get("rowData", {})
            original_sql = raw_payload.get("originalSql", "")
            
            print(f"[Worker] HISTORY_QUERY Alındı. Row: {row_data}, SQL: {original_sql}")

            # Tabloyu bul
            match = re.search(r'FROM\s+(?:(?:the|a|an)\s+)?\[?([A-Za-z_][\w\u00C0-\u017F]*)\]?', original_sql, re.IGNORECASE)
            if not match:
                match_dml = re.search(r'(?:UPDATE|INTO)\s+\[?([\w\u00C0-\u017F]+)\]?', original_sql, re.IGNORECASE)
                if match_dml:
                    table_name = match_dml.group(1)
                else:
                    final_response.update({"status": "ERROR", "errorMessage": "Orijinal sorgudan tablo adı çıkarılamadı."})
                    r.publish(RESPONSE_CHANNEL, json.dumps(final_response, default=str))
                    return
            else:
                table_name = match.group(1)
            
            # PK bul
            inspector = inspect(target_engine)
            pk_col = None
            pk_val = None
            try:
                pk_info = inspector.get_pk_constraint(table_name)
                if pk_info and pk_info.get('constrained_columns'):
                    pk_col_real = pk_info['constrained_columns'][0]
                    # Row data içinde case-insensitive ara
                    for k, v in row_data.items():
                        if k.lower() == pk_col_real.lower():
                            pk_col = pk_col_real
                            pk_val = v
                            break
            except Exception as e:
                print(f"[Worker] PK Constraint bulunamadı: {e}")
                pass
                
            if not pk_col:
                # Fallback: find 'id' or 'ID'
                for k, v in row_data.items():
                    if k.lower() == 'id':
                        pk_col = k
                        pk_val = v
                        break
            if not pk_col:
                # Get the first column as PK
                pk_col = list(row_data.keys())[0]
                pk_val = list(row_data.values())[0]
                
            # FOR SYSTEM_TIME ALL sorgusu oluştur
            if isinstance(pk_val, str):
                pk_val_clean = pk_val.replace("'", "''")
                history_sql = f"SELECT *, SysStartTime, SysEndTime FROM [{table_name}] FOR SYSTEM_TIME ALL WHERE [{pk_col}] = '{pk_val_clean}' ORDER BY CASE WHEN SysEndTime >= '9999-12-31' THEN SysStartTime ELSE SysEndTime END DESC"
            else:
                history_sql = f"SELECT *, SysStartTime, SysEndTime FROM [{table_name}] FOR SYSTEM_TIME ALL WHERE [{pk_col}] = {pk_val} ORDER BY CASE WHEN SysEndTime >= '9999-12-31' THEN SysStartTime ELSE SysEndTime END DESC"
                
            print(f"[Worker] Çalıştırılacak History SQL: {history_sql}")
            
            try:
                df = pd.read_sql(history_sql, target_engine)
                # Convert dates
                for col in df.select_dtypes(include=['datetime64', 'datetime', 'datetimetz']).columns:
                    df[col] = df[col].dt.strftime('%Y-%m-%d %H:%M:%S.%f')
                    
                final_response.update({
                    "status": "SUCCESS",
                    "resultData": df.to_dict(orient="records"),
                    "generatedSql": history_sql
                })
            except Exception as e:
                print(f"[Worker] History Hatası: {e}")
                err_str = str(e)
                if "not a system-versioned table" in err_str or "13544" in err_str:
                    final_response.update({"status": "ERROR", "errorMessage": f"📋 Bu tabloda henüz veri değişikliği yapılmamıştır. Geçmiş kaydı yalnızca UPDATE/DELETE işlemi sonrasında tutulur."})
                else:
                    final_response.update({"status": "ERROR", "errorMessage": err_str})
                
            r.publish(RESPONSE_CHANNEL, json.dumps(final_response, default=str))
            return


        # 4. NORMAL QUERY (Sorgu) VEYA SİSTEM GERİ YÜKLEME (RESTORE)
        elif request_type == "QUERY":
            if not target_engine:
                raise Exception("Veritabanı bağlantısı kurulamadı. URL eksik veya hatalı.")

            # ✨ DETERMINISTIC RESTORE (AI KULLANILMAZ) ✨
            if user_prompt.startswith("[SYSTEM_RESTORE]"):
                payload_str = user_prompt.replace("[SYSTEM_RESTORE]", "").strip()
                payload = json.loads(payload_str)
                
                # Tablo ve PK çözümü
                match = re.search(r'FROM\s+(?:(?:the|a|an)\s+)?\[?([A-Za-z_][\w\u00C0-\u017F]*)\]?', payload["originalSql"], re.IGNORECASE)
                if not match: raise Exception("Orijinal sorgudan tablo adı çıkarılamadı.")
                table_name = match.group(1)
                
                inspector = inspect(target_engine)
                pk_col = None
                try:
                    pk_info = inspector.get_pk_constraint(table_name)
                    if pk_info and pk_info.get('constrained_columns'):
                        pk_col = pk_info['constrained_columns'][0]
                except: pass
                
                if not pk_col:
                    pk_col = list(payload["rowData"].keys())[0] # Fallback: ilk kolon
                    
                pk_val = payload["rowData"].get(pk_col)
                if pk_val is None: raise Exception("Primary Key değeri bulunamadı.")

                # Programmatic UPDATE statement (Hallucination riski yok)
                set_clauses = []
                for k, v in payload["rowData"].items():
                    if k.upper() not in ['SYSSTARTTIME', 'SYSENDTIME']:
                        if v is None:
                            set_clauses.append(f"[{k}] = NULL")
                        else:
                            val_str = str(v).replace("'", "''")
                            set_clauses.append(f"[{k}] = '{val_str}'")
                
                pk_val_str = str(pk_val).replace("'", "''")
                generated_sql = f"UPDATE [{table_name}] SET {', '.join(set_clauses)} WHERE [{pk_col}] = '{pk_val_str}';"
                
                final_response.update({
                    "sqlType": "DML",
                    "generatedSql": generated_sql,
                    "status": "AWAITING_APPROVAL",
                    "answer": "Geri Yükleme Kodu Oluşturuldu. Lütfen Onaylayın.",
                    "connectionUrl": new_conn_str,
                    "dbId": raw_payload.get("dbId"),
                    "allowDdl": user_can_modify,
                    "rawPrompt": "Geçmiş Versiyona Dönüş İsteği (System Restore)"
                })
                r.publish(RESPONSE_CHANNEL, json.dumps(final_response, default=str))
                return

            # ✨ DETERMINISTIC ARCHIVE LISTING (AI KULLANILMAZ) ✨
            if user_prompt.startswith("[SYSTEM_ARCHIVE]"):
                dialect = detect_db_dialect(target_engine, raw_payload)
                if dialect != "mssql":
                    final_response.update({
                        "status": "ERROR",
                        "errorMessage": f"⚠️ Temporal Tablo Geçmişi (System-Versioned History) yalnızca Microsoft SQL Server veritabanlarında desteklenmektedir (Aktif veritabanı: {dialect.upper()})."
                    })
                    r.publish(RESPONSE_CHANNEL, json.dumps(final_response, default=str))
                    return
                payload_str = user_prompt.replace("[SYSTEM_ARCHIVE]", "").strip()
                payload = json.loads(payload_str)
                
                # Tablo çözümü
                match = re.search(r'FROM\s+(?:(?:the|a|an)\s+)?\[?([A-Za-z_][\w\u00C0-\u017F]*)\]?', payload["originalSql"], re.IGNORECASE)
                if not match: 
                    # Belki UPDATE veya INSERT ile başlıyor
                    match_dml = re.search(r'(?:UPDATE|INTO)\s+\[?([\w\u00C0-\u017F]+)\]?', payload["originalSql"], re.IGNORECASE)
                    if match_dml:
                        table_name = match_dml.group(1)
                    else:
                        raise Exception("Sorgudan tablo adı çıkarılamadı.")
                else:
                    table_name = match.group(1)
                
                archive_sql = f"SELECT TOP 100 *, SysStartTime, SysEndTime FROM [{table_name}] FOR SYSTEM_TIME ALL ORDER BY CASE WHEN SysEndTime >= '9999-12-31' THEN SysStartTime ELSE SysEndTime END DESC"
                
                start_exec = time.time()
                try:
                    df = run_sql_with_engine(target_engine, archive_sql)
                    exec_duration = int((time.time() - start_exec) * 1000)
                    
                    if df is not None and not df.empty:
                        for col in df.select_dtypes(include=['datetime64', 'datetime']).columns:
                            df[col] = df[col].dt.strftime('%Y-%m-%d %H:%M:%S')
                            
                    final_response.update({
                        "status": "SUCCESS", 
                        "resultData": df.to_dict(orient="records") if df is not None and not df.empty else [],
                        "generatedSql": archive_sql,
                        "sqlType": "DQL",
                        "executionTime": exec_duration,
                        "answer": f"{table_name} tablosuna ait sistem arşivi (Temporal History) başarıyla getirildi. Listeden dilediğiniz satırı 'Geri Yükle' butonuyla kurtarabilirsiniz."
                    })
                except Exception as e:
                    err_str = str(e)
                    if "not a system-versioned table" in err_str or "13544" in err_str:
                        final_response.update({
                            "status": "ERROR", 
                            "errorMessage": f"📋 [{table_name}] tablosunda henüz herhangi bir veri değişikliği (UPDATE/DELETE) yapılmamıştır. Geçmiş kaydı (Temporal History) yalnızca değişiklik yapılan tablolarda tutulur. Bu tabloda bir güncelleme veya silme işlemi gerçekleştirdikten sonra arşive erişebilirsiniz."
                        })
                    else:
                        final_response.update({"status": "ERROR", "errorMessage": "Arşiv listelenirken hata oluştu: " + err_str})

                final_response.update({
                    "connectionUrl": new_conn_str,
                    "dbId": raw_payload.get("dbId"),
                    "allowDdl": user_can_modify,
                    "rawPrompt": "Tüm Tablo Geçmişini Görüntüleme İsteği (System Archive)"
                })
                r.publish(RESPONSE_CHANNEL, json.dumps(final_response, default=str))
                return

            # ✨ STANDART AI SORGUSU (AutoGen Self-Correction Destekli) ✨
            mode = raw_payload.get("needsRefinement", True)
            language = (raw_payload.get("language") or "tr").lower()
            is_en = language == "en"
            try:
                if is_en:
                    eng_query = user_prompt
                else:
                    with translator_lock:
                        t_res = translator.process({"rawPrompt": user_prompt})
                    eng_query = t_res.get("englishPrompt", "").strip() or user_prompt

                if is_request_cancelled(request_id):
                    print(f"[Worker] Çeviri sonrası istek iptal edildi: {request_id}")
                    return

                schema = get_schema_meta(
                    target_engine,
                    user_query=eng_query,
                    db_url=target_url,
                )
                
                dialect = detect_db_dialect(target_engine, raw_payload)
                llm_config = {
                    "provider": raw_payload.get("llmProvider") or "ollama",
                    "model": raw_payload.get("llmModel") or "qwen2.5-coder:latest",
                    "baseUrl": raw_payload.get("llmBaseUrl") or "",
                    "apiKey": raw_payload.get("llmApiKey") or "",
                }
                analyst_report = ""
                if mode:
                    print(f"[Worker] AutoGen Self-Correction İş Akışı Başlatılıyor ({dialect}, {llm_config['provider']}/{llm_config['model']})...")
                    from agents.autogen_refiner import run_aidb_agent_workflow_sync
                    workflow_res = run_aidb_agent_workflow_sync(
                        eng_query,
                        schema,
                        request_id=request_id,
                        cancel_check=is_request_cancelled,
                        language=language,
                        engine=target_engine,
                        dialect=dialect,
                        llm_config=llm_config,
                    )
                    if workflow_res.get("cancelled") or is_request_cancelled(request_id):
                        print(f"[Worker] AutoGen iş akışı kullanıcı tarafından durduruldu: {request_id}")
                        return
                    generated_sql = clean_sql(workflow_res.get("generatedSql", ""))
                    analyst_report = workflow_res.get("report", "")
                else:
                    refiner_res = refiner.process({"translatedPrompt": eng_query, "dbSchema": schema, "useSmartMode": False, "dialect": dialect, "llmConfig": llm_config})
                    if is_request_cancelled(request_id):
                        print(f"[Worker] Refiner sonrası istek iptal edildi: {request_id}")
                        return
                    if refiner_res.get("status") == "REFINER_ERROR" and refiner_res.get("errorMessage"):
                        raw_ref_err = str(refiner_res.get("errorMessage"))
                        if "401" in raw_ref_err or "Unauthorized" in raw_ref_err:
                            raise Exception(
                                "Active AI model API key is invalid or unauthorized (401). Please check your API key in System Admin."
                                if is_en
                                else "⚠️ Aktif yapay zeka modelinin API anahtarı geçersiz veya yetkisiz (401 Unauthorized). Lütfen Sistem Yönetim Merkezi > Yapay Zeka Model Yönetimi bölümünden kontrol edin."
                            )
                        raise Exception(raw_ref_err)
                    generated_sql = clean_sql(refiner_res.get("generatedSql", ""))

                if not generated_sql: raise Exception("Could not generate SQL." if is_en else "SQL üretilemedi.")
                
                sql_type = classify_sql(generated_sql)
                final_response["sqlType"] = sql_type
                final_response["generatedSql"] = generated_sql

                # A) SELECT Sorgusu
                if sql_type == "DQL":
                    start_exec = time.time()
                    df = run_sql_with_engine(target_engine, generated_sql)
                    exec_duration = int((time.time() - start_exec) * 1000)
                    
                    chart_data = None
                    if not df.empty:
                        chart_data = generate_chart_logic(df, eng_query)
                    for col in df.select_dtypes(include=['datetime64', 'datetime']).columns:
                        df[col] = df[col].dt.strftime('%Y-%m-%d %H:%M:%S')
                    
                    fallback_answer = random.choice(ANSWERS_POOL_EN if is_en else ANSWERS_POOL)
                    final_response.update({
                        "status": "SUCCESS", "resultData": df.to_dict(orient="records"),
                        "chart": chart_data, 
                        "answer": analyst_report if analyst_report else fallback_answer,
                        "executionTime": exec_duration
                    })

                # B) DML/DDL veya UNKNOWN Sorgusu (Tam Yetkili Kullanıcılar İçin)
                elif (sql_type in ["DML", "DDL", "UNKNOWN"]) and user_can_modify:
                    final_response.update({
                        "status": "AWAITING_APPROVAL",
                        "answer": (
                            "Critical operation request received. This command will modify the database. Please review and approve the SQL code."
                            if is_en
                            else "Kritik işlem talebi alındı. Bu komut veritabanını değiştirecektir. Lütfen SQL kodunu inceleyip onaylayın."
                        )
                    })

                # C) Yetki Yoksa Direkt Reddet
                else:
                    final_response.update({
                        "status": "ERROR",
                        "errorMessage": (
                            f"❌ Permission denied: This operation aims to make permanent changes ({sql_type}) to the database. You only have read access."
                            if is_en
                            else f"❌ Yetki reddedildi: Bu işlem veritabanı üzerinde kalıcı değişiklik ({sql_type}) yapmayı amaçlamaktadır. Sadece okuma yetkiniz bulunmaktadır."
                        )
                    })
                
                if is_request_cancelled(request_id):
                    print(f"[Worker] Yanıt yayınlanmadan önce istek iptal edildi: {request_id}")
                    return

                final_response.update({
                    "connectionUrl": new_conn_str,
                    "dbId": raw_payload.get("dbId"),
                    "allowDdl": user_can_modify,
                    "rawPrompt": user_prompt
                })
                r.publish(RESPONSE_CHANNEL, json.dumps(final_response, default=str))
            except Exception as e:
                print(f"[Worker Inner Error] QUERY error: {str(e)}")
                traceback.print_exc()
                friendly_err = format_user_friendly_db_error(str(e), language)
                final_response.update({"status": "ERROR", "errorMessage": friendly_err, "connectionUrl": new_conn_str})
                r.publish(RESPONSE_CHANNEL, json.dumps(final_response, default=str))

    except Exception as e:
        print(f"[KRİTİK HATA]: {str(e)}")
        print(f"DEBUG Payload: {raw_payload if 'raw_payload' in locals() else 'Payload okunamadı'}")
        traceback.print_exc()

def main():
    max_workers = int(os.environ.get("AIDB_WORKER_THREADS", "4"))
    print(f"[*] AIDB Worker Aktif. Dinamik Bağlantı ve Çoklu İş Parçacığı Modu Devrede (ThreadPool={max_workers}).")
    cancel_thread = threading.Thread(target=_listen_cancellations, daemon=True)
    cancel_thread.start()
    p = r.pubsub()
    p.subscribe(REQUEST_CHANNEL)
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        for message in p.listen():
            if message['type'] == 'message':
                executor.submit(handle_request, message)

if __name__ == "__main__":
    main()