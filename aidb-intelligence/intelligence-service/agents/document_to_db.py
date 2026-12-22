"""Backward-compatible facade for agents.document_import."""
from agents.document_import import (
    AdaptiveMultimodalDocumentRouter,
    DocumentLayoutExtractor,
    SchemaDrivenDocumentMapper,
    _quote_ident,
    _sql_literal,
)

__all__ = [
    "DocumentLayoutExtractor",
    "SchemaDrivenDocumentMapper",
    "AdaptiveMultimodalDocumentRouter",
    "_quote_ident",
    "_sql_literal",
]
