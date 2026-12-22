import importlib
import importlib.util
import json
import os
import platform
import subprocess
import sys
import time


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


