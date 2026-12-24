"""
5-Dialect Sequential Rotation Manager for AIDB LLM-Driven E2E Test Harness.

Manages ephemeral Docker containers via testcontainers one dialect at a time
to conserve host RAM/CPU while covering PostgreSQL, MySQL, MSSQL, Oracle, and Firebird.
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence
from urllib.parse import quote_plus

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.pool import NullPool

logger = logging.getLogger("aidb.fuzzer.db_manager")

SUPPORTED_DIALECTS = ("postgres", "mysql", "mssql", "oracle", "firebird")

DIALECT_ALIASES = {
    "postgres": "postgres",
    "postgresql": "postgres",
    "pg": "postgres",
    "mysql": "mysql",
    "mariadb": "mysql",
    "mssql": "mssql",
    "sqlserver": "mssql",
    "oracle": "oracle",
    "firebird": "firebird",
    "fb": "firebird",
}

AIDB_DB_TYPE_MAP = {
    "postgres": "postgresql",
    "mysql": "mysql",
    "mssql": "mssql",
    "oracle": "oracle",
    "firebird": "firebird",
}


@dataclass
class DatabaseTarget:
    """Represents a live ephemeral database container and its connection endpoints."""

    dialect: str
    aidb_db_type: str
    host: str
    port: int
    database: str
    username: str
    password: str
    jdbc_url: str
    sqlalchemy_url: str
    container: Any = field(default=None, repr=False)
    image: str = ""
    extra_sqlalchemy_urls: List[str] = field(default_factory=list)

    def create_engine(self) -> Engine:
        """Creates a SQLAlchemy Engine with NullPool for clean teardown."""
        candidates = [self.sqlalchemy_url] + list(self.extra_sqlalchemy_urls)
        last_err: Optional[Exception] = None
        for url in candidates:
            try:
                engine = create_engine(url, poolclass=NullPool, future=True)
                with engine.connect() as conn:
                    conn.execute(text(self.health_query()))
                self.sqlalchemy_url = url
                return engine
            except Exception as exc:
                last_err = exc
        raise RuntimeError(
            f"Failed to create SQLAlchemy engine for {self.dialect}: {last_err}"
        )

    def health_query(self) -> str:
        if self.dialect == "oracle":
            return "SELECT 1 FROM DUAL"
        if self.dialect == "firebird":
            return "SELECT 1 FROM RDB$DATABASE"
        return "SELECT 1"


def normalize_dialects(raw_dialects: Optional[Sequence[str]]) -> List[str]:
    """Normalizes user-provided dialect names into canonical rotation order."""
    if not raw_dialects:
        return list(SUPPORTED_DIALECTS)
    resolved: List[str] = []
    for item in raw_dialects:
        for part in str(item).split(","):
            key = part.strip().lower()
            if not key:
                continue
            canonical = DIALECT_ALIASES.get(key)
            if not canonical:
                raise ValueError(
                    f"Unsupported dialect '{part}'. Supported: {', '.join(SUPPORTED_DIALECTS)}"
                )
            if canonical not in resolved:
                resolved.append(canonical)
    return resolved or list(SUPPORTED_DIALECTS)


def _detect_mssql_odbc_drivers() -> List[str]:
    """Returns available SQL Server ODBC drivers on the host in preference order."""
    preferred = [
        "ODBC Driver 17 for SQL Server",
        "ODBC Driver 18 for SQL Server",
        "SQL Server",
    ]
    try:
        import pyodbc

        installed = set(pyodbc.drivers())
        found = [d for d in preferred if d in installed]
        if found:
            return found
    except Exception:
        pass
    return preferred


class DialectRotationManager:
    """
    Sequentially starts and tears down Docker database containers across
    the configured dialects with fault tolerance.
    """

    def __init__(
        self,
        dialects: Optional[Sequence[str]] = None,
        startup_timeout_seconds: int = 180,
    ) -> None:
        self.dialects = normalize_dialects(dialects)
        self.startup_timeout_seconds = startup_timeout_seconds
        self._current_index = -1
        self._active_target: Optional[DatabaseTarget] = None
        self._active_engine: Optional[Engine] = None

    @property
    def active_target(self) -> Optional[DatabaseTarget]:
        return self._active_target

    @property
    def active_engine(self) -> Optional[Engine]:
        return self._active_engine

    def stop_current(self) -> None:
        """Disposes SQLAlchemy engine and stops/removes the active Docker container."""
        if self._active_engine is not None:
            try:
                self._active_engine.dispose()
            except Exception as exc:
                logger.warning("Engine dispose warning: %s", exc)
            self._active_engine = None

        if self._active_target is not None and self._active_target.container is not None:
            dialect = self._active_target.dialect
            try:
                logger.info("Stopping active %s container...", dialect)
                self._active_target.container.stop()
            except Exception as exc:
                logger.warning("Failed to cleanly stop %s container: %s", dialect, exc)
            self._active_target = None

    def rotate_next(self) -> DatabaseTarget:
        """
        Stops the current container and starts the next available dialect container.
        If a dialect fails to start due to resource/network/image issues, logs a warning
        and automatically advances to the next dialect.
        """
        self.stop_current()

        attempts = 0
        total = len(self.dialects)
        errors: Dict[str, str] = {}

        while attempts < total:
            self._current_index = (self._current_index + 1) % total
            dialect = self.dialects[self._current_index]
            attempts += 1

            try:
                logger.info("Starting container for dialect: %s", dialect)
                target = self._start_dialect(dialect)
                engine = self._wait_for_ready(target)
                self._active_target = target
                self._active_engine = engine
                logger.info(
                    "Dialect %s is ready at %s:%s (db=%s)",
                    dialect,
                    target.host,
                    target.port,
                    target.database,
                )
                return target
            except Exception as exc:
                errors[dialect] = str(exc)
                logger.warning(
                    "Dialect '%s' failed to start (%s). Skipping to next dialect.",
                    dialect,
                    exc,
                )
                self.stop_current()

        summary = "; ".join(f"{k}: {v}" for k, v in errors.items())
        raise RuntimeError(
            f"None of the configured database dialects could be started. Details: {summary}"
        )

    def _wait_for_ready(self, target: DatabaseTarget) -> Engine:
        deadline = time.monotonic() + self.startup_timeout_seconds
        last_error: Optional[Exception] = None
        while time.monotonic() < deadline:
            try:
                return target.create_engine()
            except Exception as exc:
                last_error = exc
                time.sleep(2.5)
        raise TimeoutError(
            f"Database {target.dialect} did not become ready within "
            f"{self.startup_timeout_seconds}s. Last error: {last_error}"
        )

    def _start_dialect(self, dialect: str) -> DatabaseTarget:
        if dialect == "postgres":
            return self._start_postgres()
        if dialect == "mysql":
            return self._start_mysql()
        if dialect == "mssql":
            return self._start_mssql()
        if dialect == "oracle":
            return self._start_oracle()
        if dialect == "firebird":
            return self._start_firebird()
        raise ValueError(f"Unknown dialect: {dialect}")

    def _start_postgres(self) -> DatabaseTarget:
        from testcontainers.postgres import PostgresContainer

        image = os.environ.get("AIDB_FUZZER_POSTGRES_IMAGE", "postgres:16-alpine")
        container = PostgresContainer(image)
        container.start()
        try:
            host = container.get_container_host_ip()
            port = int(container.get_exposed_port(5432))
            user = container.username
            password = container.password
            database = container.dbname

            jdbc_url = (
                f"jdbc:postgresql://{host}:{port}/{database}"
                f"?user={quote_plus(user)}&password={quote_plus(password)}"
            )
            sa_url = (
                f"postgresql+psycopg2://{quote_plus(user)}:{quote_plus(password)}"
                f"@{host}:{port}/{database}"
            )
            return DatabaseTarget(
                dialect="postgres",
                aidb_db_type=AIDB_DB_TYPE_MAP["postgres"],
                host=host,
                port=port,
                database=database,
                username=user,
                password=password,
                jdbc_url=jdbc_url,
                sqlalchemy_url=sa_url,
                container=container,
                image=image,
            )
        except Exception:
            container.stop()
            raise

    def _start_mysql(self) -> DatabaseTarget:
        from testcontainers.mysql import MySqlContainer

        image = os.environ.get("AIDB_FUZZER_MYSQL_IMAGE", "mysql:8.0")
        container = MySqlContainer(image)
        container.start()
        try:
            host = container.get_container_host_ip()
            port = int(container.get_exposed_port(3306))
            user = container.username
            password = container.password
            database = container.dbname

            jdbc_url = (
                f"jdbc:mysql://{host}:{port}/{database}"
                f"?user={quote_plus(user)}&password={quote_plus(password)}"
                f"&allowPublicKeyRetrieval=true&useSSL=false"
            )
            sa_url = (
                f"mysql+pymysql://{quote_plus(user)}:{quote_plus(password)}"
                f"@{host}:{port}/{database}?charset=utf8mb4"
            )
            return DatabaseTarget(
                dialect="mysql",
                aidb_db_type=AIDB_DB_TYPE_MAP["mysql"],
                host=host,
                port=port,
                database=database,
                username=user,
                password=password,
                jdbc_url=jdbc_url,
                sqlalchemy_url=sa_url,
                container=container,
                image=image,
            )
        except Exception:
            container.stop()
            raise

    def _start_mssql(self) -> DatabaseTarget:
        from testcontainers.mssql import SqlServerContainer

        image = os.environ.get(
            "AIDB_FUZZER_MSSQL_IMAGE", "mcr.microsoft.com/mssql/server:2022-latest"
        )
        password = os.environ.get("AIDB_FUZZER_MSSQL_PASSWORD", "AidbFuzz!2026Pass")
        container = SqlServerContainer(image=image, password=password)
        container.start()
        try:
            host = container.get_container_host_ip()
            port = int(container.get_exposed_port(1433))
            user = getattr(container, "username", "sa") or "sa"
            database = getattr(container, "dbname", "master") or "master"

            jdbc_url = (
                f"jdbc:sqlserver://{host}:{port};databaseName={database};"
                f"user={user};password={password};encrypt=false;trustServerCertificate=true"
            )

            drivers = _detect_mssql_odbc_drivers()
            sa_urls = [
                f"mssql+pyodbc://{quote_plus(user)}:{quote_plus(password)}@{host}:{port}/{database}"
                f"?driver={quote_plus(drv)}&Encrypt=no&TrustServerCertificate=yes"
                for drv in drivers
            ]
            return DatabaseTarget(
                dialect="mssql",
                aidb_db_type=AIDB_DB_TYPE_MAP["mssql"],
                host=host,
                port=port,
                database=database,
                username=user,
                password=password,
                jdbc_url=jdbc_url,
                sqlalchemy_url=sa_urls[0],
                extra_sqlalchemy_urls=sa_urls[1:],
                container=container,
                image=image,
            )
        except Exception:
            container.stop()
            raise

    def _start_oracle(self) -> DatabaseTarget:
        from testcontainers.oracle import OracleDbContainer

        image = os.environ.get("AIDB_FUZZER_ORACLE_IMAGE", "gvenzl/oracle-free:23-slim")
        container = OracleDbContainer(image)
        container.start()
        try:
            host = container.get_container_host_ip()
            port = int(container.get_exposed_port(1521))
            user = getattr(container, "username", "system") or "system"
            password = getattr(container, "password", "oracle") or "oracle"
            service = getattr(container, "dbname", "FREEPDB1") or "FREEPDB1"

            jdbc_url = (
                f"jdbc:oracle:thin:@//{host}:{port}/{service}"
                f"?user={quote_plus(user)}&password={quote_plus(password)}"
            )
            sa_url = (
                f"oracle+oracledb://{quote_plus(user)}:{quote_plus(password)}"
                f"@{host}:{port}/?service_name={service}"
            )
            return DatabaseTarget(
                dialect="oracle",
                aidb_db_type=AIDB_DB_TYPE_MAP["oracle"],
                host=host,
                port=port,
                database=service,
                username=user,
                password=password,
                jdbc_url=jdbc_url,
                sqlalchemy_url=sa_url,
                container=container,
                image=image,
            )
        except Exception:
            container.stop()
            raise

    def _start_firebird(self) -> DatabaseTarget:
        from testcontainers.core.container import DockerContainer

        image = os.environ.get("AIDB_FUZZER_FIREBIRD_IMAGE", "jacobalberty/firebird:v4.0")
        user = "SYSDBA"
        password = os.environ.get("AIDB_FUZZER_FIREBIRD_PASSWORD", "masterkey")
        db_path = "/firebird/data/aidb_fuzz.fdb"

        container = (
            DockerContainer(image)
            .with_exposed_ports(3050)
            .with_env("ISC_PASSWORD", password)
            .with_env("FIREBIRD_DATABASE", "aidb_fuzz.fdb")
            .with_env("EnableLegacyClientAuth", "true")
            .with_env("WireCrypt", "Enabled")
        )
        container.start()
        try:
            host = container.get_container_host_ip()
            port = int(container.get_exposed_port(3050))

            jdbc_url = (
                f"jdbc:firebirdsql://{host}:{port}/{db_path}"
                f"?user={quote_plus(user)}&password={quote_plus(password)}&encoding=UTF8"
            )
            sa_primary = (
                f"firebird+firebirdsql://{quote_plus(user)}:{quote_plus(password)}"
                f"@{host}:{port}/{db_path}"
            )
            sa_fallback = (
                f"firebird+firebird://{quote_plus(user)}:{quote_plus(password)}"
                f"@{host}:{port}/{db_path}"
            )
            return DatabaseTarget(
                dialect="firebird",
                aidb_db_type=AIDB_DB_TYPE_MAP["firebird"],
                host=host,
                port=port,
                database=db_path,
                username=user,
                password=password,
                jdbc_url=jdbc_url,
                sqlalchemy_url=sa_primary,
                extra_sqlalchemy_urls=[sa_fallback],
                container=container,
                image=image,
            )
        except Exception:
            container.stop()
            raise

    def __enter__(self) -> "DialectRotationManager":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.stop_current()