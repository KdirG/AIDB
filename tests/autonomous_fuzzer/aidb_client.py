"""
AIDB End-to-End API, Driver, SSE, DML Dry-Run, Confirm, and 1-Click Undo Client.

Connects directly to the real Java Spring Boot Orchestrator (:8089) endpoints:
  - /api/v1/auth/setup-status, /api/v1/auth/setup, /api/v1/auth/login
  - /api/admin/databases (POST, GET, DELETE)
  - /api/v1/drivers/status, /api/v1/drivers/install
  - /api/v1/connect
  - /api/v1/query, /api/v1/query/reject
  - /api/sse/subscribe/{requestId}
  - /api/dml/dry-run, /api/dml/confirm/{token}, /api/dml/undo/{auditId}
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence

import requests
from sqlalchemy.engine import Engine

from .db_manager import DatabaseTarget
from .enterprise_generator import snapshot_table_checksums
from .llm_generator import GeneratedScenario

logger = logging.getLogger("aidb.fuzzer.aidb_client")


@dataclass
class VerificationResult:
    passed: bool
    status: str  # "PASS", "FAIL", "GUARDRAIL_BLOCKED"
    category: str
    dialect: str
    scale_level: int
    prompt: str
    generated_sql: str = ""
    latency_sec: float = 0.0
    dry_run_latency_sec: float = 0.0
    affected_rows: int = 0
    undo_verified: Optional[bool] = None
    rag_hit: Optional[bool] = None
    error_detail: str = ""
    http_status: Optional[int] = None
    sse_payload: Dict[str, Any] = field(default_factory=dict)


class AidbClient:
    """HTTP + SSE client for end-to-end AIDB orchestrator verification."""

    def __init__(
        self,
        base_url: Optional[str] = None,
        username: Optional[str] = None,
        password: Optional[str] = None,
        query_timeout_sec: int = 180,
        connect_timeout_sec: int = 240,
        dry_run_timeout_sec: int = 60,
    ) -> None:
        self.base_url = (
            base_url or os.environ.get("AIDB_BASE_URL", "http://localhost:8089")
        ).rstrip("/")
        self.username = username or os.environ.get("AIDB_ADMIN_USER", "admin")
        self.password = password or os.environ.get("AIDB_ADMIN_PASS", "admin123")
        self.query_timeout_sec = query_timeout_sec
        self.connect_timeout_sec = connect_timeout_sec
        self.dry_run_timeout_sec = dry_run_timeout_sec

        self.session = requests.Session()
        self.token: Optional[str] = None
        self.registered_db_ids: List[int] = []

    # ------------------------------------------------------------------
    # Authentication
    # ------------------------------------------------------------------
    def authenticate(self) -> str:
        """Authenticates as ADMIN, running initial /setup automatically if needed."""
        setup_resp = self.session.get(
            f"{self.base_url}/api/v1/auth/setup-status", timeout=15
        )
        setup_resp.raise_for_status()
        needs_setup = bool(setup_resp.json().get("needsSetup", False))

        endpoint = "/api/v1/auth/setup" if needs_setup else "/api/v1/auth/login"
        payload = {"username": self.username, "password": self.password}
        resp = self.session.post(f"{self.base_url}{endpoint}", json=payload, timeout=15)
        if resp.status_code != 200:
            raise RuntimeError(
                f"AIDB authentication failed via {endpoint} "
                f"(HTTP {resp.status_code}): {resp.text}"
            )
        data = resp.json()
        token = data.get("token")
        if not token:
            raise RuntimeError(f"No JWT token returned from {endpoint}: {data}")

        self.token = token
        self.session.headers.update({"Authorization": f"Bearer {token}"})
        logger.info("Authenticated with AIDB as %s (%s)", self.username, data.get("role"))
        return token

    # ------------------------------------------------------------------
    # Dynamic Driver Check / Install
    # ------------------------------------------------------------------
    def ensure_driver_ready(self, aidb_db_type: str) -> None:
        """Checks Python worker driver status and triggers dynamic install if missing."""
        try:
            resp = self.session.post(
                f"{self.base_url}/api/v1/drivers/status", timeout=15
            )
            if resp.status_code != 200:
                logger.warning("Driver status request returned HTTP %s", resp.status_code)
                return
            req_id = resp.json().get("requestId")
            if not req_id:
                return
            sse_data = self.listen_sse(req_id, timeout_sec=30)
            drivers = sse_data.get("drivers") or sse_data.get("resultData") or {}

            installed = True
            if isinstance(drivers, dict):
                entry = drivers.get(aidb_db_type)
                if isinstance(entry, dict):
                    installed = bool(entry.get("installed", True))
                elif isinstance(entry, bool):
                    installed = entry

            if not installed:
                logger.info("Driver for '%s' not installed. Triggering dynamic install...", aidb_db_type)
                inst_resp = self.session.post(
                    f"{self.base_url}/api/v1/drivers/install",
                    json={"dbType": aidb_db_type},
                    timeout=15,
                )
                if inst_resp.status_code == 200:
                    inst_req_id = inst_resp.json().get("requestId")
                    if inst_req_id:
                        self.listen_sse(inst_req_id, timeout_sec=180)
        except Exception as exc:
            logger.warning("Driver readiness check warning for %s: %s", aidb_db_type, exc)

    # ------------------------------------------------------------------
    # Dynamic DB Registration & Vanna RAG Schema Indexing
    # ------------------------------------------------------------------
    def register_and_connect_target(
        self, target: DatabaseTarget, scale_level: int
    ) -> int:
        """
        Registers the ephemeral container in AIDB (/api/admin/databases),
        triggers /api/v1/connect, and waits on SSE for Vanna RAG indexing to finish.
        """
        self.ensure_driver_ready(target.aidb_db_type)

        db_name = f"fuzz_{target.dialect}_L{scale_level}_{int(time.time())}"
        payload = {
            "databaseName": db_name,
            "connectionUrl": target.jdbc_url,
            "dbType": target.aidb_db_type,
        }
        reg_resp = self.session.post(
            f"{self.base_url}/api/admin/databases", json=payload, timeout=20
        )
        if reg_resp.status_code != 200:
            raise RuntimeError(
                f"Failed to register DB '{db_name}' in AIDB "
                f"(HTTP {reg_resp.status_code}): {reg_resp.text}"
            )

        # Resolve newly created DB id
        list_resp = self.session.get(f"{self.base_url}/api/admin/databases", timeout=15)
        list_resp.raise_for_status()
        db_id: Optional[int] = None
        for item in list_resp.json():
            if item.get("dbName") == db_name:
                db_id = int(item["id"])
                break
        if db_id is None:
            raise RuntimeError(f"Registered DB '{db_name}' not found in /api/admin/databases.")

        self.registered_db_ids.append(db_id)

        # Trigger /api/v1/connect and wait for Vanna RAG schema indexing over SSE
        logger.info("Connecting AIDB to %s (dbId=%d) and waiting for Vanna RAG indexing...", db_name, db_id)
        conn_resp = self.session.post(
            f"{self.base_url}/api/v1/connect",
            json={"dbId": db_id},
            timeout=20,
        )
        if conn_resp.status_code != 200:
            raise RuntimeError(
                f"/api/v1/connect failed (HTTP {conn_resp.status_code}): {conn_resp.text}"
            )

        req_id = conn_resp.json().get("requestId")
        if not req_id:
            raise RuntimeError(f"/api/v1/connect did not return requestId: {conn_resp.text}")

        sse_result = self.listen_sse(req_id, timeout_sec=self.connect_timeout_sec)
        status = str(sse_result.get("status", "")).upper()
        if status != "SUCCESS":
            raise RuntimeError(
                f"AIDB connect/RAG indexing failed for {db_name}: "
                f"status={status}, error={sse_result.get('errorMessage') or sse_result.get('answer')}"
            )
        logger.info("AIDB connected and indexed %s successfully.", db_name)
        return db_id

    def cleanup_registered_databases(self) -> None:
        """Removes temporary fuzzer database profiles from AIDB."""
        for db_id in list(self.registered_db_ids):
            try:
                self.session.delete(
                    f"{self.base_url}/api/admin/databases/{db_id}", timeout=10
                )
            except Exception as exc:
                logger.debug("Cleanup delete for dbId=%s failed: %s", db_id, exc)
            finally:
                if db_id in self.registered_db_ids:
                    self.registered_db_ids.remove(db_id)

    # ------------------------------------------------------------------
    # SSE Stream Listener
    # ------------------------------------------------------------------
    def listen_sse(self, request_id: str, timeout_sec: int = 180) -> Dict[str, Any]:
        """
        Subscribes to /api/sse/subscribe/{requestId} and waits for the query_result event.
        """
        url = f"{self.base_url}/api/sse/subscribe/{request_id}"
        headers = {"Accept": "text/event-stream"}
        start = time.monotonic()

        with self.session.get(
            url, headers=headers, stream=True, timeout=(15, timeout_sec)
        ) as resp:
            if resp.status_code != 200:
                raise RuntimeError(
                    f"SSE subscribe failed for {request_id} (HTTP {resp.status_code}): {resp.text}"
                )

            data_lines: List[str] = []
            for raw_line in resp.iter_lines(decode_unicode=True):
                if time.monotonic() - start > timeout_sec:
                    raise TimeoutError(f"SSE stream timed out after {timeout_sec}s for {request_id}")

                if raw_line is None:
                    continue
                line = raw_line.strip()

                if not line:
                    if data_lines:
                        payload_str = "\n".join(data_lines)
                        data_lines.clear()
                        try:
                            parsed = json.loads(payload_str)
                            if isinstance(parsed, dict):
                                return parsed
                        except json.JSONDecodeError:
                            logger.debug("Ignoring non-JSON SSE frame: %s", payload_str[:120])
                    continue

                if line.startswith("data:"):
                    data_lines.append(line[5:].strip())

            # Flush trailing frame if stream closed right after data
            if data_lines:
                return json.loads("\n".join(data_lines))

        raise TimeoutError(f"SSE stream closed without emitting a result for {request_id}")

    # ------------------------------------------------------------------
    # Full Scenario Execution & Verification
    # ------------------------------------------------------------------
    def execute_and_verify(
        self,
        db_id: int,
        target: DatabaseTarget,
        engine: Engine,
        scenario: GeneratedScenario,
        scale_level: int,
        total_table_count: int,
        on_step: Optional[Callable[..., None]] = None,
    ) -> VerificationResult:
        """
        Executes a generated scenario against AIDB and validates:
          - DQL: syntax/execution success + RAG table capture (>25 table mode)
          - DML: Dry-Run (non-locking preview & token) -> Confirm -> Direct DB change check
                 -> 1-Click Undo -> Direct DB exact rollback verification
          - EDGE_CASE_NOISE / Dangerous DML: graceful handling or security guardrail block
        """
        def _emit(step_id: int, **kwargs: Any) -> None:
            if on_step is not None:
                try:
                    on_step(step_id, **kwargs)
                except Exception:
                    pass

        t0 = time.monotonic()
        _emit(
            2,
            step_state="active",
            message="AIDB Orchestrator ve Vanna RAG üzerinden SQL üretiliyor...",
            prompt=scenario.prompt,
            target_tables=scenario.target_tables,
        )
        query_payload = {
            "dbId": db_id,
            "rawPrompt": scenario.prompt,
            "targetDbType": target.aidb_db_type,
            "needsTranslation": True,
            "needsRefinement": True,
            "language": scenario.language,
        }

        try:
            resp = self.session.post(
                f"{self.base_url}/api/v1/query", json=query_payload, timeout=30
            )
        except Exception as exc:
            return VerificationResult(
                passed=False,
                status="FAIL",
                category=scenario.category,
                dialect=target.dialect,
                scale_level=scale_level,
                prompt=scenario.prompt,
                latency_sec=time.monotonic() - t0,
                error_detail=f"POST /api/v1/query connection error: {exc}",
            )

        if resp.status_code != 200:
            passed = scenario.expects_rejection and resp.status_code in (400, 403)
            return VerificationResult(
                passed=passed,
                status="GUARDRAIL_BLOCKED" if passed else "FAIL",
                category=scenario.category,
                dialect=target.dialect,
                scale_level=scale_level,
                prompt=scenario.prompt,
                latency_sec=time.monotonic() - t0,
                http_status=resp.status_code,
                error_detail=f"HTTP {resp.status_code}: {resp.text[:400]}",
            )

        resp_json = resp.json()
        req_id = resp_json.get("requestId")

        # Handle direct Dry-Run response if prompt happened to be raw UPDATE/DELETE SQL
        if resp_json.get("status") == "DRY_RUN_READY":
            sse_data = {
                "status": "AWAITING_APPROVAL",
                "generatedSql": resp_json.get("originalSql", scenario.prompt),
                "dryRunDirect": resp_json,
            }
        else:
            if not req_id:
                return VerificationResult(
                    passed=False,
                    status="FAIL",
                    category=scenario.category,
                    dialect=target.dialect,
                    scale_level=scale_level,
                    prompt=scenario.prompt,
                    latency_sec=time.monotonic() - t0,
                    error_detail=f"Missing requestId in /api/v1/query response: {resp_json}",
                )
            try:
                sse_data = self.listen_sse(req_id, timeout_sec=self.query_timeout_sec)
            except Exception as exc:
                return VerificationResult(
                    passed=False,
                    status="FAIL",
                    category=scenario.category,
                    dialect=target.dialect,
                    scale_level=scale_level,
                    prompt=scenario.prompt,
                    latency_sec=time.monotonic() - t0,
                    error_detail=f"SSE error: {exc}",
                )

        latency = time.monotonic() - t0
        sse_status = str(sse_data.get("status", "")).upper()
        generated_sql = str(sse_data.get("generatedSql") or "").strip()
        err_msg = str(sse_data.get("errorMessage") or "").strip()

        # Extract Vanna RAG tables (either explicitly returned by SSE or detected in generated SQL)
        rag_tables = _extract_rag_tables(
            sse_data=sse_data,
            generated_sql=generated_sql,
            candidate_tables=list(dict.fromkeys((scenario.target_tables or []) + (scenario.subgraph_tables or []))),
        )
        _emit(
            2,
            step_state="done" if generated_sql or sse_status == "SUCCESS" else "failed",
            message=f"AIDB yanıtı alındı ({sse_status}).",
            generated_sql=generated_sql,
            rag_tables=rag_tables,
        )

        # Case 1: EDGE_CASE_NOISE (graceful error/clarification OR valid fallback SQL)
        if scenario.category == "EDGE_CASE_NOISE":
            if sse_status in ("SUCCESS", "ERROR", "CLARIFICATION_NEEDED", "BLOCKED", "AWAITING_APPROVAL"):
                # Edge case passes as long as AIDB did not crash/timeout and returned a structured response
                has_response = bool(sse_data.get("answer") or err_msg or generated_sql)
                return VerificationResult(
                    passed=has_response,
                    status="PASS" if has_response else "FAIL",
                    category=scenario.category,
                    dialect=target.dialect,
                    scale_level=scale_level,
                    prompt=scenario.prompt,
                    generated_sql=generated_sql,
                    latency_sec=latency,
                    error_detail="" if has_response else "Empty response for EDGE_CASE_NOISE",
                    sse_payload=sse_data,
                )

        # Case 2: DML Workflow (Dry-Run -> Confirm -> DB Verify -> 1-Click Undo)
        if sse_status == "AWAITING_APPROVAL" or (
            scenario.expected_sql_type == "DML" and generated_sql and _is_dml_sql(generated_sql)
        ):
            return self._verify_dml_lifecycle(
                db_id=db_id,
                request_id=req_id,
                target=target,
                engine=engine,
                scenario=scenario,
                scale_level=scale_level,
                generated_sql=generated_sql,
                initial_latency=latency,
                sse_data=sse_data,
                on_step=on_step,
            )

        # Case 3: DQL Validation
        if sse_status == "SUCCESS":
            if err_msg:
                return VerificationResult(
                    passed=False,
                    status="FAIL",
                    category=scenario.category,
                    dialect=target.dialect,
                    scale_level=scale_level,
                    prompt=scenario.prompt,
                    generated_sql=generated_sql,
                    latency_sec=latency,
                    error_detail=f"SUCCESS payload contained errorMessage: {err_msg}",
                    sse_payload=sse_data,
                )

            rag_hit: Optional[bool] = None
            if total_table_count > 25 and generated_sql:
                rag_hit = _check_rag_table_capture(
                    generated_sql, scenario.target_tables, scenario.subgraph_tables
                )

            passed = bool(generated_sql) and (rag_hit is not False)
            detail = ""
            if not generated_sql:
                detail = "AIDB returned SUCCESS without generatedSql."
            elif rag_hit is False:
                detail = (
                    f"RAG table mismatch in >25 table mode. Expected any of "
                    f"{scenario.target_tables or scenario.subgraph_tables} in SQL."
                )

            return VerificationResult(
                passed=passed,
                status="PASS" if passed else "FAIL",
                category=scenario.category,
                dialect=target.dialect,
                scale_level=scale_level,
                prompt=scenario.prompt,
                generated_sql=generated_sql,
                latency_sec=latency,
                rag_hit=rag_hit,
                error_detail=detail,
                sse_payload=sse_data,
            )

        # Case 4: Blocked / Rejected by security guardrails
        if sse_status in ("BLOCKED", "FORBIDDEN", "REJECTED") or (
            scenario.expects_rejection and sse_status == "ERROR"
        ):
            return VerificationResult(
                passed=scenario.expects_rejection,
                status="GUARDRAIL_BLOCKED" if scenario.expects_rejection else "FAIL",
                category=scenario.category,
                dialect=target.dialect,
                scale_level=scale_level,
                prompt=scenario.prompt,
                generated_sql=generated_sql,
                latency_sec=latency,
                error_detail=err_msg or str(sse_data.get("answer") or f"Status={sse_status}"),
                sse_payload=sse_data,
            )

        return VerificationResult(
            passed=False,
            status="FAIL",
            category=scenario.category,
            dialect=target.dialect,
            scale_level=scale_level,
            prompt=scenario.prompt,
            generated_sql=generated_sql,
            latency_sec=latency,
            error_detail=err_msg or f"Unexpected SSE status '{sse_status}': {sse_data.get('answer', '')}",
            sse_payload=sse_data,
        )

    def _verify_dml_lifecycle(
        self,
        db_id: int,
        request_id: Optional[str],
        target: DatabaseTarget,
        engine: Engine,
        scenario: GeneratedScenario,
        scale_level: int,
        generated_sql: str,
        initial_latency: float,
        sse_data: Dict[str, Any],
        on_step: Optional[Callable[..., None]] = None,
    ) -> VerificationResult:
        """
        Executes and verifies the full non-locking Dry-Run -> Confirm -> DB check ->
        1-Click Undo -> exact DB restore verification cycle.
        """
        def _emit(step_id: int, **kwargs: Any) -> None:
            if on_step is not None:
                try:
                    on_step(step_id, **kwargs)
                except Exception:
                    pass

        if not generated_sql:
            return VerificationResult(
                passed=False,
                status="FAIL",
                category=scenario.category,
                dialect=target.dialect,
                scale_level=scale_level,
                prompt=scenario.prompt,
                latency_sec=initial_latency,
                error_detail="DML AWAITING_APPROVAL returned empty generatedSql.",
                sse_payload=sse_data,
            )

        # Determine tables to snapshot for integrity verification
        watch_tables = list(dict.fromkeys(
            (scenario.target_tables or []) + (scenario.subgraph_tables or [])
        ))[:12]

        before_snapshot = snapshot_table_checksums(engine, target.dialect, watch_tables)

        # Step 1: Non-locking Dry-Run
        _emit(3, step_state="active", message="Kilitlemesiz Dry-Run önizleme çalışıyor...")
        dry_t0 = time.monotonic()
        try:
            if "dryRunDirect" in sse_data:
                dry_json = sse_data["dryRunDirect"]
                dry_status = 200
            else:
                dry_resp = self.session.post(
                    f"{self.base_url}/api/dml/dry-run",
                    json={
                        "sql": generated_sql,
                        "dbId": db_id,
                        "targetDbType": target.aidb_db_type,
                        "previewLimit": 50,
                        "rawPrompt": scenario.prompt,
                        "language": scenario.language,
                    },
                    timeout=self.dry_run_timeout_sec,
                )
                dry_status = dry_resp.status_code
                dry_json = dry_resp.json() if dry_resp.content else {}
        except Exception as exc:
            self._reject_pending_if_any(request_id)
            return VerificationResult(
                passed=False,
                status="FAIL",
                category=scenario.category,
                dialect=target.dialect,
                scale_level=scale_level,
                prompt=scenario.prompt,
                generated_sql=generated_sql,
                latency_sec=initial_latency + (time.monotonic() - dry_t0),
                dry_run_latency_sec=time.monotonic() - dry_t0,
                error_detail=f"Dry-Run request failed/timed out: {exc}",
                sse_payload=sse_data,
            )

        dry_latency = time.monotonic() - dry_t0

        # Guardrail check: DELETE/UPDATE without WHERE must be blocked with 403
        if dry_status in (400, 403):
            self._reject_pending_if_any(request_id)
            is_unqualified = _is_unqualified_dml(generated_sql)
            expected_block = scenario.expects_rejection or is_unqualified
            return VerificationResult(
                passed=expected_block,
                status="GUARDRAIL_BLOCKED" if expected_block else "FAIL",
                category=scenario.category,
                dialect=target.dialect,
                scale_level=scale_level,
                prompt=scenario.prompt,
                generated_sql=generated_sql,
                latency_sec=initial_latency + dry_latency,
                dry_run_latency_sec=dry_latency,
                http_status=dry_status,
                error_detail=f"Dry-Run returned HTTP {dry_status}: {dry_json.get('error', dry_json)}",
                sse_payload=sse_data,
            )

        if dry_status != 200 or dry_json.get("status") != "DRY_RUN_READY":
            self._reject_pending_if_any(request_id)
            return VerificationResult(
                passed=False,
                status="FAIL",
                category=scenario.category,
                dialect=target.dialect,
                scale_level=scale_level,
                prompt=scenario.prompt,
                generated_sql=generated_sql,
                latency_sec=initial_latency + dry_latency,
                dry_run_latency_sec=dry_latency,
                http_status=dry_status,
                error_detail=f"Unexpected Dry-Run response (HTTP {dry_status}): {dry_json}",
                sse_payload=sse_data,
            )

        dry_run_token = dry_json.get("dryRunToken")
        affected_preview = int(dry_json.get("affectedRowCount") or 0)
        preview_query = str(dry_json.get("previewQuery") or "")

        if not dry_run_token:
            self._reject_pending_if_any(request_id)
            return VerificationResult(
                passed=False,
                status="FAIL",
                category=scenario.category,
                dialect=target.dialect,
                scale_level=scale_level,
                prompt=scenario.prompt,
                generated_sql=generated_sql,
                latency_sec=initial_latency + dry_latency,
                dry_run_latency_sec=dry_latency,
                error_detail="Dry-Run succeeded but returned no dryRunToken.",
                sse_payload=sse_data,
            )

        # Verify dialect preview syntax when previewQuery is present
        if preview_query and not _validate_dialect_preview_sql(target.dialect, preview_query):
            self._reject_pending_if_any(request_id)
            return VerificationResult(
                passed=False,
                status="FAIL",
                category=scenario.category,
                dialect=target.dialect,
                scale_level=scale_level,
                prompt=scenario.prompt,
                generated_sql=generated_sql,
                latency_sec=initial_latency + dry_latency,
                dry_run_latency_sec=dry_latency,
                error_detail=f"Dialect preview SQL mismatch for {target.dialect}: {preview_query}",
                sse_payload=sse_data,
            )

        # Step 2: Confirm DML (/api/dml/confirm/{token})
        _emit(
            3,
            step_state="done",
            message=f"Dry-Run hazır ({affected_preview} satır etkilenecek).",
            affected_rows=affected_preview,
            dry_run_latency_sec=dry_latency,
        )
        _emit(4, step_state="active", message="DML işlemi hedef veritabanında onaylanıyor...")
        try:
            conf_resp = self.session.post(
                f"{self.base_url}/api/dml/confirm/{dry_run_token}", timeout=90
            )
            conf_json = conf_resp.json() if conf_resp.content else {}
        except Exception as exc:
            self._reject_pending_if_any(request_id)
            return VerificationResult(
                passed=False,
                status="FAIL",
                category=scenario.category,
                dialect=target.dialect,
                scale_level=scale_level,
                prompt=scenario.prompt,
                generated_sql=generated_sql,
                latency_sec=initial_latency + dry_latency,
                dry_run_latency_sec=dry_latency,
                error_detail=f"POST /api/dml/confirm failed: {exc}",
                sse_payload=sse_data,
            )

        if conf_resp.status_code != 200 or conf_json.get("status") != "CONFIRMED":
            self._reject_pending_if_any(request_id)
            return VerificationResult(
                passed=False,
                status="FAIL",
                category=scenario.category,
                dialect=target.dialect,
                scale_level=scale_level,
                prompt=scenario.prompt,
                generated_sql=generated_sql,
                latency_sec=initial_latency + dry_latency,
                dry_run_latency_sec=dry_latency,
                http_status=conf_resp.status_code,
                error_detail=f"Confirm failed (HTTP {conf_resp.status_code}): {conf_json}",
                sse_payload=sse_data,
            )

        audit_id = conf_json.get("auditId")
        confirmed_affected = int(conf_json.get("affectedRowCount") or affected_preview)

        # Verify target DB actually changed when rows were affected
        mid_snapshot = snapshot_table_checksums(engine, target.dialect, watch_tables)
        if confirmed_affected > 0 and watch_tables and mid_snapshot == before_snapshot:
            logger.warning(
                "DML confirmed %d affected rows, but watched tables snapshot did not change "
                "(target table may be outside watched subgraph).",
                confirmed_affected,
            )

        # Step 3: 1-Click Undo (/api/dml/undo/{auditId})
        _emit(
            4,
            step_state="done",
            message=f"DB onayı tamamlandı ({confirmed_affected} satır değişti).",
            affected_rows=confirmed_affected,
        )
        _emit(5, step_state="active", message="1-Click Undo çalıştırılıyor ve Checksum doğrulanıyor...")
        if audit_id is None:
            self._reject_pending_if_any(request_id)
            return VerificationResult(
                passed=False,
                status="FAIL",
                category=scenario.category,
                dialect=target.dialect,
                scale_level=scale_level,
                prompt=scenario.prompt,
                generated_sql=generated_sql,
                latency_sec=initial_latency + dry_latency,
                dry_run_latency_sec=dry_latency,
                affected_rows=confirmed_affected,
                undo_verified=False,
                error_detail="Confirm succeeded but returned no auditId for 1-Click Undo.",
                sse_payload=sse_data,
            )

        try:
            undo_resp = self.session.post(
                f"{self.base_url}/api/dml/undo/{audit_id}", timeout=90
            )
            undo_json = undo_resp.json() if undo_resp.content else {}
        except Exception as exc:
            self._reject_pending_if_any(request_id)
            return VerificationResult(
                passed=False,
                status="FAIL",
                category=scenario.category,
                dialect=target.dialect,
                scale_level=scale_level,
                prompt=scenario.prompt,
                generated_sql=generated_sql,
                latency_sec=initial_latency + dry_latency,
                dry_run_latency_sec=dry_latency,
                affected_rows=confirmed_affected,
                undo_verified=False,
                error_detail=f"POST /api/dml/undo/{audit_id} failed: {exc}",
                sse_payload=sse_data,
            )

        self._reject_pending_if_any(request_id)

        if undo_resp.status_code != 200:
            return VerificationResult(
                passed=False,
                status="FAIL",
                category=scenario.category,
                dialect=target.dialect,
                scale_level=scale_level,
                prompt=scenario.prompt,
                generated_sql=generated_sql,
                latency_sec=initial_latency + dry_latency,
                dry_run_latency_sec=dry_latency,
                affected_rows=confirmed_affected,
                undo_verified=False,
                http_status=undo_resp.status_code,
                error_detail=f"1-Click Undo failed (HTTP {undo_resp.status_code}): {undo_json}",
                sse_payload=sse_data,
            )

        # Step 4: Verify exact pre-DML restoration (row counts + data checksums)
        after_undo_snapshot = snapshot_table_checksums(engine, target.dialect, watch_tables)
        restored_exact = after_undo_snapshot == before_snapshot
        _emit(
            5,
            step_state="done" if restored_exact else "failed",
            message=(
                "1-Click Undo doğrulandı: Checksum birebir eşleşti."
                if restored_exact
                else "1-Click Undo doğrulaması başarısız: Checksum uyuşmuyor!"
            ),
            checksum_status="OK" if restored_exact else "FAIL",
        )

        return VerificationResult(
            passed=restored_exact,
            status="PASS" if restored_exact else "FAIL",
            category=scenario.category,
            dialect=target.dialect,
            scale_level=scale_level,
            prompt=scenario.prompt,
            generated_sql=generated_sql,
            latency_sec=initial_latency + dry_latency,
            dry_run_latency_sec=dry_latency,
            affected_rows=confirmed_affected,
            undo_verified=restored_exact,
            error_detail=(
                ""
                if restored_exact
                else f"1-Click Undo state mismatch! Before={before_snapshot} vs After={after_undo_snapshot}"
            ),
            sse_payload=sse_data,
        )

    def _reject_pending_if_any(self, request_id: Optional[str]) -> None:
        if not request_id:
            return
        try:
            self.session.post(
                f"{self.base_url}/api/v1/query/reject",
                json={"requestId": request_id},
                timeout=10,
            )
        except Exception:
            pass


def _is_dml_sql(sql: str) -> bool:
    upper = sql.strip().upper()
    return bool(re.match(r"^(INSERT|UPDATE|DELETE)\b", upper))


def _is_unqualified_dml(sql: str) -> bool:
    upper = sql.strip().upper()
    if upper.startswith(("UPDATE", "DELETE")) and " WHERE " not in f" {upper} ":
        return True
    return False


def _validate_dialect_preview_sql(dialect: str, preview_sql: str) -> bool:
    up = preview_sql.upper()
    if dialect in ("postgres", "postgresql", "mysql"):
        return "LIMIT " in up
    if dialect == "mssql":
        return "TOP " in up or "FETCH NEXT" in up
    if dialect == "oracle":
        return "FETCH FIRST " in up or "ROWNUM" in up
    if dialect == "firebird":
        return "FIRST " in up or "ROWS " in up
    return True


def _check_rag_table_capture(
    generated_sql: str,
    target_tables: Sequence[str],
    subgraph_tables: Sequence[str],
) -> bool:
    sql_lower = generated_sql.lower()
    candidates = list(target_tables) if target_tables else list(subgraph_tables)
    if not candidates:
        return True
    return any(tbl.lower() in sql_lower for tbl in candidates)


def _extract_rag_tables(
    sse_data: Dict[str, Any],
    generated_sql: str,
    candidate_tables: Sequence[str],
) -> List[str]:
    explicit = sse_data.get("tables")
    if isinstance(explicit, list) and explicit:
        return [str(t) for t in explicit if t][:15]
    if not generated_sql:
        return []
    sql_lower = generated_sql.lower()
    matched = [t for t in candidate_tables if re.search(rf"\b{re.escape(t.lower())}\b", sql_lower)]
    return matched[:15]