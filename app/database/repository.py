"""Store and read documents and slices. The only module that writes rows."""

from datetime import datetime, timezone
from pathlib import Path

from app.crawler.models import Document, Slice
from app.database.connection import connect
from app.database.errors import (
    DatabaseError,
    DatabaseNotInitializedError,
    IngestionError,
    InvalidDocumentError,
)
from app.database.models import IngestResult

# Page metadata that is refreshed on every ingestion, changed content or not.
METADATA = ("canonical_url", "title", "published_at", "updated_at", "retrieved_at")


def ingest_document(
    document: Document, slices: list[Slice], *, db_path: str | Path | None = None
) -> IngestResult:
    """Insert or update one crawled page, keyed on document.url.

    - new URL: document and slices are stored ("created")
    - same content_hash: metadata is refreshed, slices are kept ("unchanged")
    - different content_hash: all slices are replaced ("updated")

    Raises InvalidDocumentError for unusable input (an already stored version is
    left as it was) and IngestionError if writing fails. Both change nothing.
    """
    slices = _validate(document, slices)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    values = [getattr(document, name) for name in METADATA]

    try:
        with connect(db_path, write=True) as db:
            row = db.execute(
                "SELECT id, content_hash FROM documents WHERE url = ?", (document.url,)
            ).fetchone()

            if row is None:
                status = "created"
                columns = ("url", *METADATA, "content_hash", "content",
                           "record_created_at", "record_updated_at")
                document_id = db.execute(
                    f"INSERT INTO documents ({', '.join(columns)}) "
                    f"VALUES ({', '.join('?' * len(columns))})",
                    (document.url, *values, document.content_hash, document.content, now, now),
                ).lastrowid
            else:
                document_id = row["id"]
                status = "unchanged" if row["content_hash"] == document.content_hash else "updated"
                assignments = ", ".join(f"{name} = ?" for name in METADATA)
                db.execute(
                    f"UPDATE documents SET {assignments}, content_hash = ?, content = ?, "
                    "record_updated_at = ? WHERE id = ?",
                    (*values, document.content_hash, document.content, now, document_id),
                )

            if status == "updated":
                db.execute("DELETE FROM slices WHERE document_id = ?", (document_id,))
            if status != "unchanged":
                db.executemany(
                    "INSERT INTO slices (slice_id, document_id, heading, content_type, "
                    "content, position) VALUES (?, ?, ?, ?, ?, ?)",
                    [(s.slice_id, document_id, s.heading, s.content_type, s.content, s.position)
                     for s in slices],
                )
            count = db.execute(
                "SELECT COUNT(*) FROM slices WHERE document_id = ?", (document_id,)
            ).fetchone()[0]
    except DatabaseNotInitializedError:
        raise
    except (DatabaseError, UnicodeError) as error:
        raise IngestionError(f"Could not store {document.url}: {error}") from error

    return IngestResult(document.url, status, document_id, count)


def _validate(document: Document, slices: list[Slice]) -> list[Slice]:
    """Return the slices worth indexing, or raise InvalidDocumentError."""
    if not document.url:
        raise InvalidDocumentError("Document has no URL")
    if not document.content_hash:
        raise InvalidDocumentError(f"No usable content (no content hash): {document.url}")
    if not document.retrieved_at:
        raise InvalidDocumentError(f"Document has no retrieved_at: {document.url}")
    usable = [item for item in slices if item.content.strip()]
    if not usable:
        raise InvalidDocumentError(f"No non-empty slices: {document.url}")
    if any(item.document_url != document.url for item in usable):
        raise InvalidDocumentError(f"Slices belong to a different document than {document.url}")
    return usable


def get_document(url: str, *, db_path: str | Path | None = None) -> Document | None:
    """The stored document for this URL, or None."""
    with connect(db_path) as db:
        row = db.execute("SELECT * FROM documents WHERE url = ?", (url,)).fetchone()
    if row is None:
        return None
    return Document(url=row["url"], content=row["content"], content_hash=row["content_hash"],
                    **{name: row[name] for name in METADATA})


def get_slices(url: str, *, db_path: str | Path | None = None) -> list[Slice]:
    """All slices of a stored document in reading order; [] if the URL is unknown."""
    with connect(db_path) as db:
        rows = db.execute(
            "SELECT s.* FROM slices s JOIN documents d ON d.id = s.document_id "
            "WHERE d.url = ? ORDER BY s.position", (url,)
        ).fetchall()
    return [Slice(row["slice_id"], url, row["heading"], row["content_type"],
                  row["content"], row["position"]) for row in rows]
