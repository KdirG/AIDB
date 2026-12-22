"""Backward-compatible facade for agents.verification."""
from agents.verification.sql_normalizer import (
    SQLGLOT_DIALECT_MAP,
    DmlOperation,
    split_sql_statements,
    strip_sql_line_comments,
    normalize_dml_sql_for_dialect,
)
from agents.verification.schema_graph import (
    SchemaGraph,
    order_operations_by_fk,
    _parse_fk_dependencies_from_schema,
)
from agents.verification.pk_deduplicator import (
    _score_record_against_doc,
    deduplicate_insert_operations,
    deduplicate_batch_insert_sql,
)
from agents.verification.rule_extractor import (
    split_document_sections,
    extract_document_context,
    should_run_rule_extraction,
    extract_rule_contract,
    _extract_markdown_table_insert_ops,
    _extract_document_entities,
    _extract_quoted_literals,
)
from agents.verification.ast_verifier import AstCoverageVerifier

__all__ = [
    "SQLGLOT_DIALECT_MAP",
    "DmlOperation",
    "split_sql_statements",
    "strip_sql_line_comments",
    "normalize_dml_sql_for_dialect",
    "SchemaGraph",
    "order_operations_by_fk",
    "_parse_fk_dependencies_from_schema",
    "_score_record_against_doc",
    "deduplicate_insert_operations",
    "deduplicate_batch_insert_sql",
    "split_document_sections",
    "extract_document_context",
    "should_run_rule_extraction",
    "extract_rule_contract",
    "_extract_markdown_table_insert_ops",
    "_extract_document_entities",
    "_extract_quoted_literals",
    "AstCoverageVerifier",
]
