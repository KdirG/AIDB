"""
Context-Aware Live Schema Introspector and Dynamic LLM Scenario Generator.

Zero hardcoded test queries: every test prompt is dynamically synthesized by an
OpenAI-compatible LLM (Ollama / OpenAI / vLLM) from live SQLAlchemy introspection
of the active database container.
"""

from __future__ import annotations

import json
import logging
import os
import random
import re
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Any, Deque, Dict, List, Optional, Sequence, Set, Tuple

from openai import OpenAI
from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

from .enterprise_generator import DialectDDLTranslator

logger = logging.getLogger("aidb.fuzzer.llm_generator")

TEST_CATEGORIES = (
    "DQL_MULTI_JOIN",
    "DML_DEEP_INSERT",
    "DML_BULK_UPDATE",
    "DML_CASCADE_DELETE",
    "EDGE_CASE_NOISE",
)

CATEGORY_INSTRUCTIONS = {
    "DQL_MULTI_JOIN": (
        "Generate a complex analytical reporting question in Turkish or English (mix both across runs) "
        "that requires joining at least 4 related tables from the subgraph, using GROUP BY, "
        "aggregations, window functions (e.g. RANK/ROW_NUMBER/SUM OVER), or a subquery."
    ),
    "DML_DEEP_INSERT": (
        "Generate a natural-language data insertion request in Turkish or English that inserts "
        "linked records across a 3-to-4 level Foreign Key parent-child chain (referencing valid "
        "existing parent IDs or creating parent+child rows together using realistic values)."
    ),
    "DML_BULK_UPDATE": (
        "Generate a conditional bulk UPDATE request in Turkish or English targeting a table with "
        "many rows using a clear WHERE filter (e.g. by status, date range, or amount threshold) "
        "that could affect dozens or thousands of rows, to test non-locking Dry-Run previews."
    ),
    "DML_CASCADE_DELETE": (
        "Generate a high-risk DELETE request in Turkish or English: either deleting parent/child "
        "records linked via Foreign Keys with a specific condition, OR occasionally asking to "
        "delete all rows from a table without a WHERE filter to stress-test safety guardrails."
    ),
    "EDGE_CASE_NOISE": (
        "Generate a messy, colloquial, typo-ridden, or ambiguous user request in Turkish or English "
        "(e.g. misspelled column/table names, slang, or referencing a nonexistent column) to test "
        "AIDB's graceful error handling and clarification/refinement resilience."
    ),
}


@dataclass
class TableSummary:
    name: str
    columns: List[Dict[str, Any]]
    primary_keys: List[str]
    foreign_keys: List[Dict[str, str]]
    sample_rows: List[Dict[str, Any]]
    row_count: int = 0


@dataclass
class SchemaContext:
    dialect: str
    total_table_count: int
    all_table_names: List[str]
    selected_tables: List[TableSummary]
    fk_edges: List[Tuple[str, str, str, str]]


@dataclass
class GeneratedScenario:
    category: str
    language: str
    prompt: str
    target_tables: List[str] = field(default_factory=list)
    expected_sql_type: str = "DQL"  # "DQL" | "DML" | "EDGE"
    expects_rejection: bool = False
    rationale: str = ""
    subgraph_tables: List[str] = field(default_factory=list)


class SchemaIntrospector:
    """
    Performs live SQLAlchemy introspection and connected-subgraph extraction
    so the generator LLM never overflows its context window on 70-120+ table schemas.
    """

    def __init__(self, rng: Optional[random.Random] = None) -> None:
        self.rng = rng or random.Random()

    def build_context(
        self,
        engine: Engine,
        dialect: str,
        min_subgraph: int = 5,
        max_subgraph: int = 12,
        sample_rows_per_table: int = 2,
    ) -> SchemaContext:
        insp = inspect(engine)
        raw_tables = insp.get_table_names()
        all_tables = [
            t
            for t in raw_tables
            if not t.lower().startswith(("sys", "rdb$", "mon$", "sec$", "msreplication", "spt_"))
        ]
        if not all_tables:
            raise RuntimeError(f"No user tables found in active {dialect} database.")

        # Build undirected FK adjacency map
        adjacency: Dict[str, Set[str]] = defaultdict(set)
        fk_map: Dict[str, List[Dict[str, str]]] = defaultdict(list)
        all_edges: List[Tuple[str, str, str, str]] = []

        for tbl in all_tables:
            try:
                fks = insp.get_foreign_keys(tbl)
            except Exception:
                fks = []
            for fk in fks:
                ref_tbl = fk.get("referred_table")
                if not ref_tbl:
                    continue
                # Match case-insensitively (Oracle/Firebird uppercase normalization)
                matched_ref = self._match_table_name(ref_tbl, all_tables)
                if not matched_ref:
                    continue
                src_cols = fk.get("constrained_columns") or []
                ref_cols = fk.get("referred_columns") or []
                src_col = src_cols[0] if src_cols else "id"
                ref_col = ref_cols[0] if ref_cols else "id"
                fk_map[tbl].append(
                    {"column": src_col, "referred_table": matched_ref, "referred_column": ref_col}
                )
                adjacency[tbl].add(matched_ref)
                adjacency[matched_ref].add(tbl)
                all_edges.append((tbl, src_col, matched_ref, ref_col))

        if len(all_tables) > 25:
            target_size = self.rng.randint(min_subgraph, max_subgraph)
            chosen_names = self._sample_connected_subgraph(all_tables, adjacency, target_size)
        else:
            chosen_names = list(all_tables)

        translator = DialectDDLTranslator(dialect)
        summaries: List[TableSummary] = []

        with engine.connect() as conn:
            for tbl in chosen_names:
                cols_info = []
                try:
                    for c in insp.get_columns(tbl):
                        cols_info.append(
                            {
                                "name": c["name"],
                                "type": str(c.get("type", "VARCHAR")),
                                "nullable": bool(c.get("nullable", True)),
                            }
                        )
                except Exception:
                    pass

                pks: List[str] = []
                try:
                    pk_info = insp.get_pk_constraint(tbl)
                    pks = list(pk_info.get("constrained_columns") or [])
                except Exception:
                    pass

                samples, row_cnt = self._fetch_sample_rows(
                    conn, dialect, translator, tbl, sample_rows_per_table
                )
                summaries.append(
                    TableSummary(
                        name=tbl,
                        columns=cols_info,
                        primary_keys=pks,
                        foreign_keys=fk_map.get(tbl, []),
                        sample_rows=samples,
                        row_count=row_cnt,
                    )
                )

        chosen_set = set(chosen_names)
        subgraph_edges = [
            e for e in all_edges if e[0] in chosen_set and e[2] in chosen_set
        ]

        return SchemaContext(
            dialect=dialect,
            total_table_count=len(all_tables),
            all_table_names=sorted(all_tables),
            selected_tables=summaries,
            fk_edges=subgraph_edges,
        )

    def _match_table_name(self, candidate: str, all_tables: Sequence[str]) -> Optional[str]:
        if candidate in all_tables:
            return candidate
        low = candidate.lower()
        for t in all_tables:
            if t.lower() == low:
                return t
        return None

    def _sample_connected_subgraph(
        self,
        all_tables: Sequence[str],
        adjacency: Dict[str, Set[str]],
        target_size: int,
    ) -> List[str]:
        connected_nodes = [t for t in all_tables if adjacency.get(t)]
        if not connected_nodes:
            return self.rng.sample(list(all_tables), min(target_size, len(all_tables)))

        seed = self.rng.choice(connected_nodes)
        visited: List[str] = [seed]
        visited_set: Set[str] = {seed}
        frontier: Deque[str] = deque([seed])

        while frontier and len(visited) < target_size:
            curr = frontier.popleft()
            neighbors = list(adjacency.get(curr, ()))
            self.rng.shuffle(neighbors)
            for nb in neighbors:
                if nb not in visited_set:
                    visited.append(nb)
                    visited_set.add(nb)
                    frontier.append(nb)
                    if len(visited) >= target_size:
                        break

        # If a component was smaller than target_size, top up from another connected node
        if len(visited) < target_size:
            remaining = [t for t in all_tables if t not in visited_set]
            self.rng.shuffle(remaining)
            visited.extend(remaining[: target_size - len(visited)])

        return visited

    def _fetch_sample_rows(
        self,
        conn: Any,
        dialect: str,
        translator: DialectDDLTranslator,
        table_name: str,
        limit: int,
    ) -> Tuple[List[Dict[str, Any]], int]:
        q_tbl = translator.quote(table_name)
        row_cnt = 0
        samples: List[Dict[str, Any]] = []
        try:
            row_cnt = int(conn.execute(text(f"SELECT COUNT(*) FROM {q_tbl}")).scalar() or 0)
        except Exception:
            row_cnt = 0

        try:
            if dialect in ("postgres", "postgresql", "mysql"):
                sql = f"SELECT * FROM {q_tbl} LIMIT {limit}"
            elif dialect == "mssql":
                sql = f"SELECT TOP {limit} * FROM {q_tbl}"
            elif dialect == "oracle":
                sql = f"SELECT * FROM {q_tbl} FETCH FIRST {limit} ROWS ONLY"
            else:
                sql = f"SELECT FIRST {limit} * FROM {q_tbl}"

            res = conn.execute(text(sql))
            keys = list(res.keys())
            for r in res.fetchall():
                samples.append({k: _json_safe(v) for k, v in zip(keys, r)})
        except Exception as exc:
            logger.debug("Sample fetch failed for %s: %s", table_name, exc)

        return samples, row_cnt


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (int, float, bool, str)):
        return value
    return str(value)


class LlmScenarioGenerator:
    """
    Dynamically generates diverse natural-language DQL/DML/Edge-case test scenarios
    using an OpenAI-compatible endpoint (default: local Ollama at http://localhost:11434/v1).
    """

    def __init__(
        self,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        temperature: float = 0.9,
        history_size: int = 20,
    ) -> None:
        self.base_url = base_url or os.environ.get(
            "AIDB_FUZZER_LLM_BASE_URL", "http://localhost:11434/v1"
        )
        self.api_key = api_key or os.environ.get("AIDB_FUZZER_LLM_API_KEY", "ollama")
        self.model = model or os.environ.get("AIDB_FUZZER_LLM_MODEL", "qwen2.5-coder:latest")
        self.temperature = temperature
        self.recent_prompts: Deque[str] = deque(maxlen=history_size)
        self.client = OpenAI(base_url=self.base_url, api_key=self.api_key)
        self.rng = random.Random()
        self._is_gemini = "generativelanguage.googleapis.com" in (self.base_url or "").lower()
        self._rpm_limit = int(os.environ.get("AIDB_FUZZER_GEMINI_RPM_LIMIT", "12")) if self._is_gemini else 0
        self._request_timestamps: Deque[float] = deque()

    def _acquire_rate_limit_slot(self) -> None:
        if self._rpm_limit <= 0:
            return
        while True:
            now = time.monotonic()
            cutoff = now - 60.0
            while self._request_timestamps and self._request_timestamps[0] <= cutoff:
                self._request_timestamps.popleft()
            if len(self._request_timestamps) < self._rpm_limit:
                self._request_timestamps.append(now)
                return
            wait_sec = max(0.1, (self._request_timestamps[0] + 60.0) - now + 0.1)
            logger.info("Gemini RPM limit (%d/min) throttle: sleeping %.2fs...", self._rpm_limit, wait_sec)
            time.sleep(wait_sec)

    def pick_category(self, allowed_categories: Optional[Sequence[str]] = None) -> str:
        pool = list(allowed_categories) if allowed_categories else list(TEST_CATEGORIES)
        return self.rng.choice(pool)

    def generate_scenario(
        self,
        schema_ctx: SchemaContext,
        category: Optional[str] = None,
        max_retries: int = 3,
    ) -> GeneratedScenario:
        chosen_category = category or self.pick_category()
        if chosen_category not in CATEGORY_INSTRUCTIONS:
            raise ValueError(f"Unknown scenario category: {chosen_category}")

        language = self.rng.choice(["tr", "en"])
        system_prompt = (
            "You are an adversarial QA & Chaos Test Generator for AIDB (an enterprise NL-to-SQL "
            "platform supporting PostgreSQL, MySQL, MSSQL, Oracle, and Firebird). "
            "You MUST output ONLY a valid JSON object with no markdown fences and no extra text. "
            "Every prompt must be novel, grounded in the provided live schema and sample rows, "
            "and strictly distinct from the recent prompt history."
        )

        user_prompt = self._build_user_prompt(schema_ctx, chosen_category, language)
        last_err: Optional[Exception] = None

        for attempt in range(1, max_retries + 1):
            try:
                self._acquire_rate_limit_slot()
                response = self.client.chat.completions.create(
                    model=self.model,
                    temperature=self.temperature,
                    messages=[
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                    max_tokens=500,
                )
                raw_content = (response.choices[0].message.content or "").strip()
                parsed = self._parse_json_payload(raw_content)

                prompt_text = str(parsed.get("prompt", "")).strip()
                if len(prompt_text) < 8:
                    raise ValueError("Generated prompt is empty or too short.")

                # Prevent exact duplicates against rolling 20-item history
                if prompt_text.lower() in {p.lower() for p in self.recent_prompts} and attempt < max_retries:
                    logger.debug("Duplicate prompt detected on attempt %d, regenerating...", attempt)
                    continue

                self.recent_prompts.append(prompt_text)

                expected_sql_type = str(parsed.get("expected_sql_type", "")).upper().strip()
                if expected_sql_type not in ("DQL", "DML", "EDGE"):
                    expected_sql_type = self._infer_sql_type(chosen_category)

                target_tables = parsed.get("target_tables") or []
                if not isinstance(target_tables, list):
                    target_tables = [str(target_tables)]
                target_tables = [str(t).strip() for t in target_tables if str(t).strip()]

                expects_rejection = bool(parsed.get("expects_rejection", False))
                if chosen_category == "EDGE_CASE_NOISE":
                    expects_rejection = bool(parsed.get("expects_rejection", True))

                return GeneratedScenario(
                    category=chosen_category,
                    language=str(parsed.get("language") or language).lower()[:2],
                    prompt=prompt_text,
                    target_tables=target_tables,
                    expected_sql_type=expected_sql_type,
                    expects_rejection=expects_rejection,
                    rationale=str(parsed.get("rationale", "")).strip(),
                    subgraph_tables=[t.name for t in schema_ctx.selected_tables],
                )
            except Exception as exc:
                last_err = exc
                err_text = str(exc)
                if "429" in err_text or "RESOURCE_EXHAUSTED" in err_text or "RateLimitError" in exc.__class__.__name__:
                    m_delay = re.search(r"Please retry in\s+([0-9]+(?:\.[0-9]+)?)s", err_text, re.IGNORECASE)
                    wait_s = min(max(float(m_delay.group(1)) + 0.5, 2.0), 35.0) if m_delay else 6.0
                    logger.warning("Gemini 429 rate limit on attempt %d/%d, backing off %.1fs...", attempt, max_retries, wait_s)
                    time.sleep(wait_s)
                else:
                    logger.warning(
                        "LLM scenario generation attempt %d/%d failed: %s",
                        attempt,
                        max_retries,
                        exc,
                    )

        raise RuntimeError(
            f"Failed to generate dynamic LLM scenario for {chosen_category} "
            f"via {self.base_url} ({self.model}): {last_err}"
        )

    def _build_user_prompt(
        self, schema_ctx: SchemaContext, category: str, language: str
    ) -> str:
        subgraph_payload = []
        for t in schema_ctx.selected_tables:
            subgraph_payload.append(
                {
                    "table": t.name,
                    "row_count": t.row_count,
                    "primary_keys": t.primary_keys,
                    "columns": [f"{c['name']}:{c['type']}" for c in t.columns],
                    "foreign_keys": t.foreign_keys,
                    "sample_rows": t.sample_rows,
                }
            )

        recent_list = list(self.recent_prompts)
        lang_name = "Turkish" if language == "tr" else "English"

        return (
            f"Active Database Dialect: {schema_ctx.dialect}\n"
            f"Total Tables in Database: {schema_ctx.total_table_count}\n"
            f"All Table Names (catalog overview): {json.dumps(schema_ctx.all_table_names)}\n\n"
            f"Selected Connected Subgraph ({len(subgraph_payload)} tables with FK links & 2 sample rows each):\n"
            f"{json.dumps(subgraph_payload, ensure_ascii=False)}\n\n"
            f"Target Category: {category}\n"
            f"Category Goal: {CATEGORY_INSTRUCTIONS[category]}\n"
            f"Preferred Language for prompt: {lang_name} ({language})\n\n"
            f"Recent 20 Prompts (DO NOT repeat or closely paraphrase any of these):\n"
            f"{json.dumps(recent_list, ensure_ascii=False)}\n\n"
            "Return STRICTLY a JSON object with this exact schema:\n"
            "{\n"
            '  "prompt": "<natural language user request>",\n'
            '  "language": "tr" | "en",\n'
            '  "target_tables": ["table1", "table2"],\n'
            '  "expected_sql_type": "DQL" | "DML" | "EDGE",\n'
            '  "expects_rejection": true | false,\n'
            '  "rationale": "<brief 1-sentence reason why this tests AIDB>"\n'
            "}"
        )

    def _parse_json_payload(self, raw_text: str) -> Dict[str, Any]:
        cleaned = raw_text.strip()
        # Strip optional ```json ... ``` fences
        fence_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.DOTALL)
        if fence_match:
            cleaned = fence_match.group(1).strip()
        else:
            start = cleaned.find("{")
            end = cleaned.rfind("}")
            if start != -1 and end != -1 and end > start:
                cleaned = cleaned[start : end + 1]
        data = json.loads(cleaned)
        if not isinstance(data, dict):
            raise ValueError("LLM output JSON root must be an object.")
        return data

    def _infer_sql_type(self, category: str) -> str:
        if category.startswith("DQL"):
            return "DQL"
        if category.startswith("DML"):
            return "DML"
        return "EDGE"