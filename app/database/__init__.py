"""AgentSearch storage: SQLite documents, slices and an FTS5 index."""

from app.database.connection import DEFAULT_DB_PATH, initialize_database
from app.database.errors import (
    DatabaseError,
    DatabaseNotInitializedError,
    IngestionError,
    InvalidDocumentError,
)
from app.database.models import IngestResult
from app.database.repository import get_document, get_slices, ingest_document

__all__ = [
    "DEFAULT_DB_PATH", "DatabaseError", "DatabaseNotInitializedError", "IngestResult",
    "IngestionError", "InvalidDocumentError", "get_document", "get_slices",
    "ingest_document", "initialize_database",
]
