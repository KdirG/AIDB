"""
AIDB LLM-Driven E2E Test Harness Runner.

Runs an infinite loop (until Ctrl+C or --max-rounds) rotating sequentially across
PostgreSQL, MySQL, MSSQL, Oracle, and Firebird Docker containers, building Level 1/2/3
enterprise schemas, generating zero-hardcoded scenarios via LLM, verifying AIDB
end-to-end (DQL, RAG, Dry-Run, Confirm, 1-Click Undo), logging failures to JSONL,
and printing a live terminal dashboard plus final dialect-breakdown summary.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import signal
import sys
import time
import webbrowser
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from .aidb_client import AidbClient, VerificationResult
from .dashboard_server import DashboardServer, FuzzerDashboardState
from .db_manager import DialectRotationManager, SUPPORTED_DIALECTS
from .enterprise_generator import EnterpriseSchemaGenerator
from .llm_generator import LlmScenarioGenerator, SchemaIntrospector, TEST_CATEGORIES

console = Console()
logger = logging.getLogger("aidb.fuzzer.runner")

DEFAULT_LOG_PATH = Path(__file__).resolve().parent / "logs" / "failed_cases.jsonl"
DEFAULT_SEMANTIC_LOG_PATH = Path(__file__).resolve().parent / "logs" / "semantic_mismatches.jsonl"


def _load_local_env() -> None:
    """Loads gitignored .env.local from repo root into os.environ (without overwriting existing vars)."""
    cur = Path(__file__).resolve().parent
    for _ in range(5):
        candidate = cur / ".env.local"
        if candidate.is_file():
            try:
                for raw in candidate.read_text(encoding="utf-8").splitlines():
                    line = raw.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    key, val = line.split("=", 1)
                    key = key.strip()
                    val = val.strip().strip('"').strip("'")
                    if key and key not in os.environ:
                        os.environ[key] = val
            except Exception as exc:
                logger.debug("Could not load .env.local: %s", exc)
            break
        if cur.parent == cur:
            break
        cur = cur.parent

DIALECT_DISPLAY = {
    "postgres": "PostgreSQL",
    "mysql": "MySQL",
    "mssql": "MSSQL",
    "oracle": "Oracle",
    "firebird": "Firebird",
}


@dataclass
class DialectStats:
    total: int = 0
    passed: int = 0
    failed: int = 0
    guardrail_blocked: int = 0
    dql_total: int = 0
    dql_passed: int = 0
    dml_total: int = 0
    dml_passed: int = 0
    edge_total: int = 0
    edge_passed: int = 0
    total_latency: float = 0.0

    @property
    def success_rate(self) -> float:
        return (self.passed / self.total * 100.0) if self.total else 0.0

    @property
    def avg_latency(self) -> float:
        return (self.total_latency / self.total) if self.total else 0.0


@dataclass
class FuzzerStats:
    started_at: float = field(default_factory=time.monotonic)
    per_dialect: Dict[str, DialectStats] = field(
        default_factory=lambda: defaultdict(DialectStats)
    )

    def record(self, res: VerificationResult) -> None:
        st = self.per_dialect[res.dialect]
        st.total += 1
        st.total_latency += res.latency_sec
        if res.passed:
            st.passed += 1
        else:
            st.failed += 1
        if res.status == "GUARDRAIL_BLOCKED":
            st.guardrail_blocked += 1

        if res.category.startswith("DQL"):
            st.dql_total += 1
            if res.passed:
                st.dql_passed += 1
        elif res.category.startswith("DML"):
            st.dml_total += 1
            if res.passed:
                st.dml_passed += 1
        else:
            st.edge_total += 1
            if res.passed:
                st.edge_passed += 1


class FailureLogger:
    """Appends failed test cases immediately to failed_cases.jsonl."""

    def __init__(self, log_path: Path = DEFAULT_LOG_PATH) -> None:
        self.log_path = log_path
        self.log_path.parent.mkdir(parents=True, exist_ok=True)

    def log_failure(self, round_num: int, res: VerificationResult) -> None:
        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "round": round_num,
            "dialect": res.dialect,
            "scale_level": res.scale_level,
            "category": res.category,
            "status": res.status,
            "prompt": res.prompt,
            "generated_sql": res.generated_sql,
            "latency_sec": round(res.latency_sec, 3),
            "dry_run_latency_sec": round(res.dry_run_latency_sec, 3),
            "affected_rows": res.affected_rows,
            "undo_verified": res.undo_verified,
            "rag_hit": res.rag_hit,
            "http_status": res.http_status,
            "error_detail": res.error_detail,
            "sse_payload": res.sse_payload,
        }
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def detect_semantic_mismatches(scenario: Any, generated_sql: str) -> List[str]:
    """
    Deterministic semantic audit for PASS rounds (0 extra LLM calls).
    Flags SQL that executed without DB error but missed required tables,
    SQL verb, or quoted literal values from the user prompt.
    """
    reasons: List[str] = []
    category = getattr(scenario, "category", "") or ""
    if category == "EDGE_CASE_NOISE":
        return reasons

    sql = (generated_sql or "").strip()
    if not sql:
        return ["Generated SQL is empty on a PASS result."]

    sql_upper = sql.upper()
    sql_lower = sql.lower()
    prompt = getattr(scenario, "prompt", "") or ""
    prompt_lower = prompt.lower()

    # 1) SQL verb vs category check
    if category == "DML_BULK_UPDATE" and not re.search(r"\bUPDATE\b", sql_upper):
        reasons.append("Expected UPDATE statement for DML_BULK_UPDATE.")
    elif category == "DML_DEEP_INSERT" and not re.search(r"\bINSERT\b", sql_upper):
        reasons.append("Expected INSERT statement for DML_DEEP_INSERT.")
    elif category == "DML_CASCADE_DELETE" and not re.search(r"\bDELETE\b", sql_upper):
        reasons.append("Expected DELETE statement for DML_CASCADE_DELETE.")
    elif category == "DQL_MULTI_JOIN" and not re.match(r"^\s*(?:SELECT|WITH)\b", sql_upper):
        reasons.append("Expected SELECT/WITH statement for DQL_MULTI_JOIN.")

    # 2) Target tables explicitly mentioned in prompt (or all target_tables for deep insert/delete)
    target_tables = list(getattr(scenario, "target_tables", None) or [])
    missing_tables = []
    for tbl in target_tables:
        t_clean = str(tbl).strip().lower()
        if not t_clean:
            continue
        mentioned_in_prompt = bool(re.search(rf"\b{re.escape(t_clean)}\b", prompt_lower))
        if mentioned_in_prompt or category in ("DML_DEEP_INSERT", "DML_CASCADE_DELETE"):
            if not re.search(rf"\b{re.escape(t_clean)}\b", sql_lower):
                missing_tables.append(tbl)
    if missing_tables:
        reasons.append(f"Missing target table(s) in SQL: {missing_tables}")

    # 3) Single-quoted literal values in prompt must appear in SQL (catches status/code/name drift)
    quoted_literals = re.findall(r"'([^']{2,80})'", prompt)
    missing_literals = []
    for lit in quoted_literals:
        lit_clean = lit.strip()
        if not lit_clean:
            continue
        # Ignore Turkish possessive suffixes accidentally captured inside quotes or table names
        if lit_clean.lower() not in sql_lower:
            missing_literals.append(lit_clean)
    if missing_literals:
        reasons.append(f"Missing prompt literal(s) in SQL: {missing_literals}")

    return reasons


class SemanticMismatchLogger:
    """Appends PASS rounds that exhibit semantic SQL drift to semantic_mismatches.jsonl."""

    def __init__(self, log_path: Path = DEFAULT_SEMANTIC_LOG_PATH) -> None:
        self.log_path = log_path
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_path.touch(exist_ok=True)
        self.count = 0

    def log_mismatch(
        self,
        round_num: int,
        scenario: Any,
        res: VerificationResult,
        reasons: List[str],
    ) -> None:
        self.count += 1
        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "round": round_num,
            "dialect": res.dialect,
            "scale_level": res.scale_level,
            "category": res.category,
            "status": "PASS_SEMANTIC_MISMATCH",
            "prompt": res.prompt,
            "target_tables": list(getattr(scenario, "target_tables", None) or []),
            "generated_sql": res.generated_sql,
            "mismatch_reasons": reasons,
            "latency_sec": round(res.latency_sec, 3),
            "dry_run_latency_sec": round(res.dry_run_latency_sec, 3),
            "affected_rows": res.affected_rows,
            "undo_verified": res.undo_verified,
            "rag_hit": res.rag_hit,
            "sse_payload": res.sse_payload,
        }
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="AIDB 5-Dialect Enterprise LLM-Driven E2E Test Harness"
    )
    parser.add_argument(
        "--dialects",
        type=str,
        default=",".join(SUPPORTED_DIALECTS),
        help="Comma-separated dialects to rotate (default: postgres,mysql,mssql,oracle,firebird)",
    )
    parser.add_argument(
        "--rounds-per-dialect",
        type=int,
        default=25,
        help="Number of test rounds before rotating to the next database container (default: 25)",
    )
    parser.add_argument(
        "--scales",
        type=str,
        default="1,2,3",
        help="Comma-separated scale levels to cycle (1=Small, 2=70+ ERP, 3=120+ Enterprise; default: 1,2,3)",
    )
    parser.add_argument(
        "--l3-rows",
        type=int,
        default=250_000,
        help="Target row count for Level 3 Heavy Enterprise scale (default: 250000)",
    )
    parser.add_argument(
        "--max-rounds",
        type=int,
        default=0,
        help="Maximum total rounds to run (0 = infinite until Ctrl+C)",
    )
    parser.add_argument(
        "--aidb-url",
        type=str,
        default=os.environ.get("AIDB_BASE_URL", "http://localhost:8089"),
        help="AIDB Spring Boot Orchestrator URL (default: http://localhost:8089)",
    )
    parser.add_argument(
        "--admin-user",
        type=str,
        default=os.environ.get("AIDB_ADMIN_USER", "admin"),
        help="AIDB Admin username",
    )
    parser.add_argument(
        "--admin-pass",
        type=str,
        default=os.environ.get("AIDB_ADMIN_PASS", "admin123"),
        help="AIDB Admin password",
    )
    parser.add_argument(
        "--llm-base-url",
        type=str,
        default=os.environ.get("AIDB_FUZZER_LLM_BASE_URL", "http://localhost:11434/v1"),
        help="OpenAI-compatible LLM base URL for dynamic scenario generation",
    )
    parser.add_argument(
        "--llm-model",
        type=str,
        default=os.environ.get("AIDB_FUZZER_LLM_MODEL", "qwen2.5-coder:latest"),
        help="LLM model name for dynamic scenario generation",
    )
    parser.add_argument(
        "--llm-api-key",
        type=str,
        default=os.environ.get("AIDB_FUZZER_LLM_API_KEY", "ollama"),
        help="LLM API key (default: ollama)",
    )
    parser.add_argument(
        "--temperature",
        type=float,
        default=0.9,
        help="LLM sampling temperature for high scenario diversity (default: 0.9)",
    )
    parser.add_argument(
        "--try-download-chinook",
        action="store_true",
        help="Attempt to download open-source Chinook SQL for Level 1 before falling back to built-in DDL",
    )
    parser.add_argument(
        "--log-file",
        type=str,
        default=str(DEFAULT_LOG_PATH),
        help="Path to JSONL failure log file",
    )
    parser.add_argument(
        "--semantic-log-file",
        type=str,
        default=str(DEFAULT_SEMANTIC_LOG_PATH),
        help="Path to JSONL log file for PASS rounds with semantic SQL mismatches",
    )
    parser.add_argument(
        "--no-ui",
        action="store_true",
        help="Disable automatic browser launch for the Live Web Dashboard (server still runs unless port is 0)",
    )
    parser.add_argument(
        "--ui-port",
        type=int,
        default=8095,
        help="Port for the Live Web Dashboard FastAPI server (default: 8095, 0 = disable web server)",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable verbose debug logging",
    )
    return parser.parse_args(argv)


def _render_round_output(round_num: int, res: VerificationResult, scale_label: str) -> None:
    dialect_name = DIALECT_DISPLAY.get(res.dialect, res.dialect.upper())
    if res.status == "PASS":
        badge = "[bold green]PASS[/bold green]"
        border = "green"
    elif res.status == "GUARDRAIL_BLOCKED":
        badge = "[bold yellow]GUARDRAIL_BLOCKED (PASS)[/bold yellow]"
        border = "yellow"
    else:
        badge = "[bold red]FAIL[/bold red]"
        border = "red"

    extras: List[str] = []
    if res.rag_hit is not None:
        extras.append(f"RAG={'HIT' if res.rag_hit else 'MISS'}")
    if res.undo_verified is not None:
        extras.append(f"Undo={'EXACT' if res.undo_verified else 'MISMATCH'}")
    if res.affected_rows:
        extras.append(f"AffectedRows={res.affected_rows}")
    extra_str = f" | {' | '.join(extras)}" if extras else ""

    sql_preview = (res.generated_sql or "<none>").replace("\n", " ")
    if len(sql_preview) > 220:
        sql_preview = sql_preview[:217] + "..."

    body_lines = [
        f"[bold cyan]Dialect:[/bold cyan] {dialect_name}  |  "
        f"[bold cyan]Scale:[/bold cyan] {scale_label}  |  "
        f"[bold cyan]Category:[/bold cyan] {res.category}",
        f"[bold white]Prompt:[/bold white] {res.prompt}",
        f"[bold magenta]SQL:[/bold magenta] {sql_preview}",
        f"[bold white]Result:[/bold white] {badge}  |  "
        f"[bold white]Latency:[/bold white] {res.latency_sec:.2f}s{extra_str}",
    ]
    if res.error_detail:
        body_lines.append(f"[bold red]Detail:[/bold red] {res.error_detail[:300]}")

    console.print(
        Panel(
            "\n".join(body_lines),
            title=f"Round #{round_num}",
            border_style=border,
            expand=True,
        )
    )


def _render_summary(stats: FuzzerStats, log_path: Path) -> None:
    elapsed = time.monotonic() - stats.started_at
    table = Table(
        title=f"AIDB LLM-Driven E2E Test Harness Summary (Elapsed: {elapsed:.1f}s)",
        show_lines=True,
    )
    table.add_column("Dialect", style="bold cyan")
    table.add_column("Total", justify="right")
    table.add_column("Pass Rate", justify="right")
    table.add_column("DQL (Pass/Tot)", justify="right")
    table.add_column("DML (Pass/Tot)", justify="right")
    table.add_column("Edge (Pass/Tot)", justify="right")
    table.add_column("Guardrail", justify="right")
    table.add_column("Avg Latency", justify="right")

    grand_total = 0
    grand_passed = 0
    grand_dql_p = grand_dql_t = 0
    grand_dml_p = grand_dml_t = 0
    grand_edge_p = grand_edge_t = 0
    grand_guard = 0
    grand_lat = 0.0

    for dialect_key in SUPPORTED_DIALECTS:
        if dialect_key not in stats.per_dialect:
            continue
        st = stats.per_dialect[dialect_key]
        grand_total += st.total
        grand_passed += st.passed
        grand_dql_p += st.dql_passed
        grand_dql_t += st.dql_total
        grand_dml_p += st.dml_passed
        grand_dml_t += st.dml_total
        grand_edge_p += st.edge_passed
        grand_edge_t += st.edge_total
        grand_guard += st.guardrail_blocked
        grand_lat += st.total_latency

        rate_color = "green" if st.success_rate >= 80 else ("yellow" if st.success_rate >= 50 else "red")
        table.add_row(
            DIALECT_DISPLAY.get(dialect_key, dialect_key),
            str(st.total),
            f"[{rate_color}]{st.success_rate:.1f}%[/{rate_color}]",
            f"{st.dql_passed}/{st.dql_total}",
            f"{st.dml_passed}/{st.dml_total}",
            f"{st.edge_passed}/{st.edge_total}",
            str(st.guardrail_blocked),
            f"{st.avg_latency:.2f}s",
        )

    overall_rate = (grand_passed / grand_total * 100.0) if grand_total else 0.0
    overall_lat = (grand_lat / grand_total) if grand_total else 0.0
    table.add_row(
        "[bold]TOTAL[/bold]",
        f"[bold]{grand_total}[/bold]",
        f"[bold]{overall_rate:.1f}%[/bold]",
        f"[bold]{grand_dql_p}/{grand_dql_t}[/bold]",
        f"[bold]{grand_dml_p}/{grand_dml_t}[/bold]",
        f"[bold]{grand_edge_p}/{grand_edge_t}[/bold]",
        f"[bold]{grand_guard}[/bold]",
        f"[bold]{overall_lat:.2f}s[/bold]",
    )

    console.print()
    console.print(table)
    console.print(f"[dim]Failure log file: {log_path}[/dim]")


def run_fuzzer(args: argparse.Namespace) -> int:
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    dialects = [d.strip() for d in args.dialects.split(",") if d.strip()]
    scales = [int(s.strip()) for s in args.scales.split(",") if s.strip()]
    if not scales:
        scales = [1, 2, 3]

    stop_requested = False

    def _handle_signal(signum, _frame):
        nonlocal stop_requested
        stop_requested = True
        console.print("\n[bold yellow]Shutdown signal received. Cleaning up active container...[/bold yellow]")

    signal.signal(signal.SIGINT, _handle_signal)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_signal)

    console.print(
        Panel(
            f"[bold]Target AIDB:[/bold] {args.aidb_url}\n"
            f"[bold]Dialects:[/bold] {', '.join(dialects)} (rotate every {args.rounds_per_dialect} rounds)\n"
            f"[bold]Scales:[/bold] {scales} (L3 target rows: {args.l3_rows:,})\n"
            f"[bold]Scenario LLM:[/bold] {args.llm_model} @ {args.llm_base_url} (temp={args.temperature})\n"
            f"[bold]Live Dashboard:[/bold] {f'http://localhost:{args.ui_port}' if args.ui_port > 0 else 'Disabled'}\n"
            f"[bold]Failure Log:[/bold] {args.log_file}\n"
            f"[bold]Semantic Mismatch Log:[/bold] {args.semantic_log_file}\n"
            "Press Ctrl+C at any time to stop cleanly and view dialect summary.",
            title="AIDB LLM-Driven E2E Test Harness",
            border_style="cyan",
        )
    )

    log_path = Path(args.log_file)
    semantic_log_path = Path(args.semantic_log_file)
    dashboard_state = FuzzerDashboardState(log_path=log_path)
    dashboard_server: Optional[DashboardServer] = None
    if args.ui_port > 0:
        dashboard_server = DashboardServer(state=dashboard_state, port=args.ui_port)
        dashboard_server.start()
        if not args.no_ui:
            try:
                webbrowser.open(dashboard_server.url)
            except Exception as exc:
                logger.debug("Could not auto-open browser: %s", exc)

    db_manager = DialectRotationManager(dialects=dialects)
    schema_gen = EnterpriseSchemaGenerator(
        target_rows_l3=args.l3_rows,
        try_download_chinook=args.try_download_chinook,
    )
    introspector = SchemaIntrospector()
    llm_gen = LlmScenarioGenerator(
        base_url=args.llm_base_url,
        api_key=args.llm_api_key,
        model=args.llm_model,
        temperature=args.temperature,
    )
    aidb_client = AidbClient(
        base_url=args.aidb_url,
        username=args.admin_user,
        password=args.admin_pass,
    )
    failure_logger = FailureLogger(log_path)
    semantic_logger = SemanticMismatchLogger(semantic_log_path)
    stats = FuzzerStats()

    round_num = 0
    scale_cursor = 0

    try:
        dashboard_state.set_banner_status("INITIALIZING", "AIDB kimlik doğrulaması yapılıyor...")
        aidb_client.authenticate()

        while not stop_requested:
            dashboard_state.wait_if_paused(lambda: stop_requested)
            if stop_requested or (args.max_rounds > 0 and round_num >= args.max_rounds):
                break

            # Clear any pending skip request before starting the next container
            dashboard_state.consume_skip_dialect()
            dashboard_state.set_banner_status("ROTATING", "Sıradaki veritabanı konteyneri başlatılıyor...")

            # Start next database dialect sequentially
            target = db_manager.rotate_next()
            engine = db_manager.active_engine
            assert engine is not None

            dashboard_state.set_banner_status(
                "RUNNING",
                f"{DIALECT_DISPLAY.get(target.dialect, target.dialect)} konteyneri hazır.",
                dialect=target.dialect,
            )

            # Cycle through scales across container rotations
            rounds_left_for_dialect = args.rounds_per_dialect
            rounds_per_scale = max(1, args.rounds_per_dialect // len(scales))

            while rounds_left_for_dialect > 0 and not stop_requested:
                dashboard_state.wait_if_paused(lambda: stop_requested)
                if stop_requested or dashboard_state.is_skip_dialect_requested():
                    break
                if args.max_rounds > 0 and round_num >= args.max_rounds:
                    break

                scale_level = scales[scale_cursor % len(scales)]
                scale_cursor += 1
                batch_rounds = min(rounds_per_scale, rounds_left_for_dialect)

                console.print(
                    f"\n[bold blue]Building Scale Level {scale_level} on "
                    f"{DIALECT_DISPLAY.get(target.dialect, target.dialect)}...[/bold blue]"
                )
                dashboard_state.set_banner_status(
                    "RUNNING",
                    f"Seviye {scale_level} şeması oluşturuluyor ve Vanna RAG indeksleniyor...",
                    dialect=target.dialect,
                    scale_level=scale_level,
                )
                try:
                    build_res = schema_gen.build_scale(
                        engine=engine,
                        dialect=target.dialect,
                        scale_level=scale_level,
                        reset_existing=True,
                    )
                    db_id = aidb_client.register_and_connect_target(target, scale_level)
                    dashboard_state.set_banner_status(
                        "RUNNING",
                        f"Seviye {scale_level} hazır ({build_res.table_count} tablo, {build_res.total_rows:,} satır).",
                        dialect=target.dialect,
                        scale_level=scale_level,
                        scale_label=build_res.scale_label,
                        total_table_count=build_res.table_count,
                    )
                except Exception as exc:
                    logger.error(
                        "Failed to build/register scale L%d on %s: %s",
                        scale_level,
                        target.dialect,
                        exc,
                    )
                    break

                for local_i in range(batch_rounds):
                    dashboard_state.wait_if_paused(lambda: stop_requested)
                    if (
                        stop_requested
                        or dashboard_state.is_skip_dialect_requested()
                        or (args.max_rounds > 0 and round_num >= args.max_rounds)
                    ):
                        break

                    round_num += 1
                    rounds_left_for_dialect -= 1
                    category = TEST_CATEGORIES[(round_num - 1) % len(TEST_CATEGORIES)]

                    dashboard_state.start_round(
                        round_num=round_num,
                        dialect=target.dialect,
                        scale_level=scale_level,
                        scale_label=build_res.scale_label,
                        category=category,
                        total_table_count=build_res.table_count,
                    )

                    try:
                        schema_ctx = introspector.build_context(engine, target.dialect)
                        scenario = llm_gen.generate_scenario(schema_ctx, category=category)
                        dashboard_state.update_step(
                            1,
                            step_state="done",
                            message="Senaryo üretildi, AIDB'ye gönderiliyor...",
                            prompt=scenario.prompt,
                            target_tables=scenario.target_tables,
                        )
                    except Exception as exc:
                        err_res = VerificationResult(
                            passed=False,
                            status="FAIL",
                            category=category,
                            dialect=target.dialect,
                            scale_level=scale_level,
                            prompt="<LLM scenario generation failed>",
                            error_detail=str(exc),
                        )
                        stats.record(err_res)
                        failure_logger.log_failure(round_num, err_res)
                        dashboard_state.update_step(1, step_state="failed", error_detail=str(exc))
                        dashboard_state.complete_round(round_num, err_res, stats.per_dialect)
                        _render_round_output(round_num, err_res, build_res.scale_label)
                        continue

                    result = aidb_client.execute_and_verify(
                        db_id=db_id,
                        target=target,
                        engine=engine,
                        scenario=scenario,
                        scale_level=scale_level,
                        total_table_count=build_res.table_count,
                        on_step=dashboard_state.update_step,
                    )
                    stats.record(result)
                    if not result.passed:
                        failure_logger.log_failure(round_num, result)
                    elif result.status == "PASS":
                        sem_reasons = detect_semantic_mismatches(scenario, result.generated_sql)
                        if sem_reasons:
                            semantic_logger.log_mismatch(round_num, scenario, result, sem_reasons)
                            console.print(
                                f"[bold yellow]Semantic Mismatch (logged to {semantic_log_path.name}):[/bold yellow] "
                                + " | ".join(sem_reasons)
                            )
                    dashboard_state.complete_round(round_num, result, stats.per_dialect)
                    _render_round_output(round_num, result, build_res.scale_label)

                # Clean up registered DB profile before rebuilding next scale or rotating
                aidb_client.cleanup_registered_databases()

    except KeyboardInterrupt:
        console.print("\n[bold yellow]Interrupted by user (Ctrl+C). Cleaning up...[/bold yellow]")
    except Exception as exc:
        console.print(f"\n[bold red]Fatal fuzzer error: {exc}[/bold red]")
        logger.exception("Fatal fuzzer error")
        return 1
    finally:
        dashboard_state.set_banner_status("STOPPED", "Fuzzer durduruldu, kaynaklar temizleniyor...")
        aidb_client.cleanup_registered_databases()
        db_manager.stop_current()
        if dashboard_server is not None:
            dashboard_server.stop()
        _render_summary(stats, log_path)

    return 0


def main() -> None:
    _load_local_env()
    args = parse_args()
    sys.exit(run_fuzzer(args))


if __name__ == "__main__":
    main()