"""
Live Web Dashboard Server (FastAPI + SSE) for AIDB LLM-Driven E2E Test Harness.

Runs in a background daemon thread inside runner.py on http://localhost:8095,
streaming real-time execution trace events over Server-Sent Events (SSE),
exposing thread-safe Pause/Resume and Next-Dialect controls, and serving
live-filtered failed cases from logs/failed_cases.jsonl.
"""

from __future__ import annotations

import asyncio
import json
import logging
import queue
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

import uvicorn
from fastapi import FastAPI, Query
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse

from .db_manager import SUPPORTED_DIALECTS

logger = logging.getLogger("aidb.fuzzer.dashboard")

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
DASHBOARD_HTML_PATH = TEMPLATES_DIR / "dashboard.html"

PIPELINE_STEPS = [
    {"id": 1, "key": "LLM_GENERATING", "label": "1. LLM Soru Üretiyor"},
    {"id": 2, "key": "AIDB_QUERY", "label": "2. AIDB RAG & SQL Üretimi"},
    {"id": 3, "key": "DRY_RUN", "label": "3. Dry-Run Önizleme"},
    {"id": 4, "key": "DB_CONFIRM", "label": "4. DB Onay"},
    {"id": 5, "key": "UNDO_VERIFY", "label": "5. 1-Click Undo Doğrulama"},
]


class FuzzerDashboardState:
    """
    Thread-safe shared state between the synchronous fuzzer runner thread
    and the async FastAPI/Uvicorn dashboard server.
    """

    def __init__(self, log_path: Path) -> None:
        self.log_path = log_path
        self._lock = threading.RLock()
        self._subscribers: Set[queue.Queue[str]] = set()

        # Thread-safe control flags
        self._paused = False
        self._resume_event = threading.Event()
        self._resume_event.set()  # Not paused initially
        self._skip_dialect_event = threading.Event()

        self.started_at_epoch = time.time()
        self._state: Dict[str, Any] = {
            "status": "INITIALIZING",  # INITIALIZING | RUNNING | PAUSED | ROTATING | STOPPED
            "paused": False,
            "skip_dialect_pending": False,
            "round_num": 0,
            "active_dialect": "",
            "active_scale_level": 0,
            "active_scale_label": "",
            "active_category": "",
            "total_table_count": 0,
            "current_step": 0,  # 0=idle, 1..5=active step
            "step_statuses": {str(i): "pending" for i in range(1, 6)},
            "step_message": "Fuzzer başlatılıyor...",
            "prompt": "",
            "generated_sql": "",
            "rag_tables": [],
            "target_tables": [],
            "affected_rows": None,
            "dry_run_latency_sec": None,
            "checksum_status": "N/A",  # "OK" | "FAIL" | "N/A"
            "round_result": "",  # "PASS" | "FAIL" | "GUARDRAIL_BLOCKED" | ""
            "error_detail": "",
            "round_started_at": None,  # epoch float
            "round_elapsed_sec": 0.0,
            "dialect_stats": {
                d: {
                    "total": 0,
                    "passed": 0,
                    "failed": 0,
                    "guardrail_blocked": 0,
                    "dql_total": 0,
                    "dql_passed": 0,
                    "dml_total": 0,
                    "dml_passed": 0,
                    "success_rate": 0.0,
                    "avg_latency": 0.0,
                }
                for d in SUPPORTED_DIALECTS
            },
            "recent_rounds": [],
            "started_at_epoch": self.started_at_epoch,
        }

    # ------------------------------------------------------------------
    # Thread-safe Controls (called from FastAPI endpoints & runner loop)
    # ------------------------------------------------------------------
    def toggle_pause(self) -> bool:
        with self._lock:
            self._paused = not self._paused
            if self._paused:
                self._resume_event.clear()
                self._state["paused"] = True
                self._state["status"] = "PAUSED"
                self._state["step_message"] = "Kullanıcı tarafından duraklatıldı."
            else:
                self._resume_event.set()
                self._state["paused"] = False
                self._state["status"] = "RUNNING"
                self._state["step_message"] = "Test döngüsü devam ediyor..."
            paused_now = self._paused
        self._broadcast("control_update", self.get_snapshot())
        return paused_now

    def request_next_dialect(self) -> None:
        with self._lock:
            self._skip_dialect_event.set()
            self._state["skip_dialect_pending"] = True
            self._state["step_message"] = "Sonraki veritabanı lehçesine geçiş istendi..."
            # If paused, resume so the loop can advance to the next dialect
            if self._paused:
                self._paused = False
                self._resume_event.set()
                self._state["paused"] = False
                self._state["status"] = "ROTATING"
        self._broadcast("control_update", self.get_snapshot())

    def consume_skip_dialect(self) -> bool:
        if self._skip_dialect_event.is_set():
            self._skip_dialect_event.clear()
            with self._lock:
                self._state["skip_dialect_pending"] = False
            return True
        return False

    def is_skip_dialect_requested(self) -> bool:
        return self._skip_dialect_event.is_set()

    def wait_if_paused(self, stop_check) -> None:
        """Blocks the runner loop cleanly while paused, checking stop_check every 0.25s."""
        while not self._resume_event.is_set():
            if stop_check():
                return
            self._resume_event.wait(timeout=0.25)

    # ------------------------------------------------------------------
    # State Updates (called from runner.py & aidb_client.py)
    # ------------------------------------------------------------------
    def set_banner_status(
        self,
        status: str,
        message: str,
        dialect: Optional[str] = None,
        scale_level: Optional[int] = None,
        scale_label: Optional[str] = None,
        total_table_count: Optional[int] = None,
    ) -> None:
        with self._lock:
            self._state["status"] = "PAUSED" if self._paused else status
            self._state["step_message"] = message
            if dialect is not None:
                self._state["active_dialect"] = dialect
            if scale_level is not None:
                self._state["active_scale_level"] = scale_level
            if scale_label is not None:
                self._state["active_scale_label"] = scale_label
            if total_table_count is not None:
                self._state["total_table_count"] = total_table_count
        self._broadcast("dialect_change", self.get_snapshot())

    def start_round(
        self,
        round_num: int,
        dialect: str,
        scale_level: int,
        scale_label: str,
        category: str,
        total_table_count: int,
    ) -> None:
        now = time.time()
        with self._lock:
            self._state.update(
                {
                    "status": "PAUSED" if self._paused else "RUNNING",
                    "round_num": round_num,
                    "active_dialect": dialect,
                    "active_scale_level": scale_level,
                    "active_scale_label": scale_label,
                    "active_category": category,
                    "total_table_count": total_table_count,
                    "current_step": 1,
                    "step_statuses": {
                        "1": "active",
                        "2": "pending",
                        "3": "pending",
                        "4": "pending",
                        "5": "pending",
                    },
                    "step_message": "LLM canlı şemadan yeni senaryo üretiyor...",
                    "prompt": "",
                    "generated_sql": "",
                    "rag_tables": [],
                    "target_tables": [],
                    "affected_rows": None,
                    "dry_run_latency_sec": None,
                    "checksum_status": "N/A",
                    "round_result": "",
                    "error_detail": "",
                    "round_started_at": now,
                    "round_elapsed_sec": 0.0,
                }
            )
        self._broadcast("step_update", self.get_snapshot())

    def update_step(
        self,
        step_id: int,
        step_state: str = "active",
        message: Optional[str] = None,
        prompt: Optional[str] = None,
        generated_sql: Optional[str] = None,
        rag_tables: Optional[List[str]] = None,
        target_tables: Optional[List[str]] = None,
        affected_rows: Optional[int] = None,
        dry_run_latency_sec: Optional[float] = None,
        checksum_status: Optional[str] = None,
        error_detail: Optional[str] = None,
    ) -> None:
        with self._lock:
            statuses = self._state["step_statuses"]
            for prev in range(1, step_id):
                if statuses.get(str(prev)) in ("pending", "active"):
                    statuses[str(prev)] = "done"
            statuses[str(step_id)] = step_state
            self._state["current_step"] = step_id

            if message is not None:
                self._state["step_message"] = message
            if prompt is not None:
                self._state["prompt"] = prompt
            if generated_sql is not None:
                self._state["generated_sql"] = generated_sql
            if rag_tables is not None:
                self._state["rag_tables"] = list(rag_tables)
            if target_tables is not None:
                self._state["target_tables"] = list(target_tables)
            if affected_rows is not None:
                self._state["affected_rows"] = affected_rows
            if dry_run_latency_sec is not None:
                self._state["dry_run_latency_sec"] = round(dry_run_latency_sec, 3)
            if checksum_status is not None:
                self._state["checksum_status"] = checksum_status
            if error_detail is not None:
                self._state["error_detail"] = error_detail
            if self._state["round_started_at"]:
                self._state["round_elapsed_sec"] = round(
                    time.time() - self._state["round_started_at"], 2
                )
        self._broadcast("step_update", self.get_snapshot())

    def complete_round(
        self,
        round_num: int,
        result: Any,
        all_dialect_stats: Dict[str, Any],
    ) -> None:
        with self._lock:
            statuses = self._state["step_statuses"]
            is_dml = result.category.startswith("DML") or result.undo_verified is not None
            if not is_dml:
                statuses["1"] = "done"
                statuses["2"] = "done" if result.passed else "failed"
                statuses["3"] = "skipped"
                statuses["4"] = "skipped"
                statuses["5"] = "skipped"
            else:
                for i in range(1, 6):
                    cur = statuses.get(str(i))
                    if cur == "active":
                        statuses[str(i)] = "done" if result.passed else "failed"
                    elif cur == "pending":
                        statuses[str(i)] = "done" if result.passed else "skipped"

            checksum = "N/A"
            if result.undo_verified is True:
                checksum = "OK"
            elif result.undo_verified is False:
                checksum = "FAIL"

            self._state["round_result"] = result.status
            self._state["prompt"] = result.prompt or self._state["prompt"]
            self._state["generated_sql"] = result.generated_sql or self._state["generated_sql"]
            self._state["affected_rows"] = (
                result.affected_rows if is_dml else self._state["affected_rows"]
            )
            self._state["checksum_status"] = checksum
            self._state["error_detail"] = result.error_detail or ""
            self._state["round_elapsed_sec"] = round(result.latency_sec, 2)
            self._state["round_started_at"] = None
            self._state["step_message"] = (
                f"Tur #{round_num} tamamlandı: {result.status} ({result.latency_sec:.2f}s)"
            )

            # Update per-dialect stats snapshot
            for d_key, st in all_dialect_stats.items():
                self._state["dialect_stats"][d_key] = {
                    "total": st.total,
                    "passed": st.passed,
                    "failed": st.failed,
                    "guardrail_blocked": st.guardrail_blocked,
                    "dql_total": st.dql_total,
                    "dql_passed": st.dql_passed,
                    "dml_total": st.dml_total,
                    "dml_passed": st.dml_passed,
                    "success_rate": round(st.success_rate, 1),
                    "avg_latency": round(st.avg_latency, 2),
                }

            recent_entry = {
                "round": round_num,
                "dialect": result.dialect,
                "scale_level": result.scale_level,
                "category": result.category,
                "status": result.status,
                "passed": result.passed,
                "latency_sec": round(result.latency_sec, 2),
                "prompt": result.prompt or "",
                "generated_sql": result.generated_sql or "",
                "affected_rows": result.affected_rows,
                "checksum_status": checksum,
                "error_detail": result.error_detail or "",
            }
            recent = self._state["recent_rounds"]
            recent.insert(0, recent_entry)
            if len(recent) > 50:
                del recent[50:]

        self._broadcast("round_complete", self.get_snapshot())

    def get_snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return json.loads(json.dumps(self._state))

    # ------------------------------------------------------------------
    # SSE Subscriber Management
    # ------------------------------------------------------------------
    def subscribe(self) -> queue.Queue[str]:
        q: queue.Queue[str] = queue.Queue(maxsize=100)
        with self._lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q: queue.Queue[str]) -> None:
        with self._lock:
            self._subscribers.discard(q)

    def _broadcast(self, event_name: str, payload: Dict[str, Any]) -> None:
        frame = f"event: {event_name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
        with self._lock:
            dead: List[queue.Queue[str]] = []
            for q in self._subscribers:
                try:
                    q.put_nowait(frame)
                except queue.Full:
                    try:
                        q.get_nowait()
                        q.put_nowait(frame)
                    except Exception:
                        dead.append(q)
            for q in dead:
                self._subscribers.discard(q)

    # ------------------------------------------------------------------
    # Failed Cases JSONL Reader
    # ------------------------------------------------------------------
    def read_failed_cases(
        self,
        dialect: Optional[str] = None,
        category: Optional[str] = None,
        limit: int = 200,
    ) -> List[Dict[str, Any]]:
        if not self.log_path.exists():
            return []
        items: List[Dict[str, Any]] = []
        try:
            with self.log_path.open("r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if dialect and str(rec.get("dialect", "")).lower() != dialect.lower():
                        continue
                    if category and str(rec.get("category", "")).upper() != category.upper():
                        continue
                    items.append(rec)
        except Exception as exc:
            logger.debug("Error reading failed_cases.jsonl: %s", exc)
            return []

        items.reverse()  # Newest first
        return items[: max(1, min(limit, 1000))]


def create_dashboard_app(state: FuzzerDashboardState) -> FastAPI:
    """Builds the lightweight FastAPI application for the live fuzzer UI."""
    app = FastAPI(title="AIDB LLM-Driven E2E Test Harness Live Dashboard", docs_url=None, redoc_url=None)

    @app.get("/", response_class=HTMLResponse)
    async def serve_dashboard() -> HTMLResponse:
        if not DASHBOARD_HTML_PATH.exists():
            return HTMLResponse(
                "<h1>Dashboard template not found</h1>", status_code=500
            )
        return HTMLResponse(DASHBOARD_HTML_PATH.read_text(encoding="utf-8"))

    @app.get("/api/fuzzer/state")
    async def get_state() -> JSONResponse:
        return JSONResponse(state.get_snapshot())

    @app.get("/api/fuzzer/stream")
    async def stream_events() -> StreamingResponse:
        sub_q = state.subscribe()

        async def event_generator():
            try:
                # Immediately emit current snapshot on connect
                snap = state.get_snapshot()
                yield f"event: state_snapshot\ndata: {json.dumps(snap, ensure_ascii=False)}\n\n"

                while True:
                    try:
                        frame = await asyncio.to_thread(sub_q.get, True, 15.0)
                        yield frame
                    except queue.Empty:
                        yield "event: heartbeat\ndata: {}\n\n"
            except asyncio.CancelledError:
                pass
            finally:
                state.unsubscribe(sub_q)

        return StreamingResponse(
            event_generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @app.post("/api/fuzzer/pause")
    async def toggle_pause() -> JSONResponse:
        paused = state.toggle_pause()
        return JSONResponse({"paused": paused, "status": "PAUSED" if paused else "RUNNING"})

    @app.post("/api/fuzzer/next-dialect")
    async def next_dialect() -> JSONResponse:
        state.request_next_dialect()
        return JSONResponse({"status": "NEXT_DIALECT_REQUESTED"})

    @app.get("/api/fuzzer/failures")
    async def get_failures(
        dialect: Optional[str] = Query(default=None),
        category: Optional[str] = Query(default=None),
        limit: int = Query(default=200, ge=1, le=1000),
    ) -> JSONResponse:
        rows = state.read_failed_cases(dialect=dialect, category=category, limit=limit)
        return JSONResponse({"count": len(rows), "items": rows})

    return app


class DashboardServer:
    """Runs the FastAPI dashboard via Uvicorn in a background daemon thread."""

    def __init__(
        self,
        state: FuzzerDashboardState,
        host: str = "127.0.0.1",
        port: int = 8095,
    ) -> None:
        self.state = state
        self.host = host
        self.port = port
        self.url = f"http://localhost:{port}"
        self._app = create_dashboard_app(state)
        self._server: Optional[uvicorn.Server] = None
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        config = uvicorn.Config(
            self._app,
            host=self.host,
            port=self.port,
            log_level="warning",
            access_log=False,
        )
        self._server = uvicorn.Server(config)
        # Prevent uvicorn from overriding runner.py's SIGINT handler
        self._server.install_signal_handlers = lambda: None  # type: ignore[method-assign]

        self._thread = threading.Thread(
            target=self._server.run,
            name="aidb-fuzzer-dashboard",
            daemon=True,
        )
        self._thread.start()

        # Wait briefly until server signals startup or thread exits
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if self._server.started:
                break
            if not self._thread.is_alive():
                break
            time.sleep(0.05)

        logger.info("Live E2E Test Harness Dashboard listening at %s", self.url)

    def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=3.0)
        logger.info("Live E2E Test Harness Dashboard stopped cleanly.")