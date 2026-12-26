"""Connections and schema. All table definitions live here."""

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from app.database.errors import DatabaseError, DatabaseNotInitializedError

DEFAULT_DB_PATH = Path(__file__).resolve().parents[2] / "data" / "agentsearch.db"
BUSY_TIMEOUT_SECONDS = 10.0

# The triggers keep slices_fts in step with slices and documents, including
# cascaded deletes, so application code never writes to the index directly.
SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id                INTEGER PRIMARY KEY,
    url               TEXT NOT NULL UNIQUE,
    canonical_url     TEXT,
    title             TEXT,
    published_at      TEXT,
    updated_at        TEXT,
    retrieved_at      TEXT NOT NULL,
    content_hash      TEXT NOT NULL CHECK (content_hash <> ''),
    content           TEXT NOT NULL,
    record_created_at TEXT NOT NULL,
    record_updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_documents_content_hash ON documents(content_hash);

CREATE TABLE IF NOT EXISTS slices (
    id           INTEGER PRIMARY KEY,
    slice_id     TEXT NOT NULL UNIQUE,
    document_id  INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    heading      TEXT,
    content_type TEXT NOT NULL,
    content      TEXT NOT NULL,
    position     INTEGER NOT NULL CHECK (position >= 0),
    UNIQUE (document_id, position)
);

CREATE VIRTUAL TABLE IF NOT EXISTS slices_fts USING fts5(
    title, heading, content, tokenize = 'porter unicode61'
);

CREATE TRIGGER IF NOT EXISTS slices_after_insert AFTER INSERT ON slices BEGIN
    INSERT INTO slices_fts (rowid, title, heading, content)
    VALUES (new.id, (SELECT title FROM documents WHERE id = new.document_id),
            new.heading, new.content);
END;
CREATE TRIGGER IF NOT EXISTS slices_after_delete AFTER DELETE ON slices BEGIN
    DELETE FROM slices_fts WHERE rowid = old.id;
END;
CREATE TRIGGER IF NOT EXISTS slices_after_update AFTER UPDATE ON slices BEGIN
    DELETE FROM slices_fts WHERE rowid = old.id;
    INSERT INTO slices_fts (rowid, title, heading, content)
    VALUES (new.id, (SELECT title FROM documents WHERE id = new.document_id),
            new.heading, new.content);
END;
CREATE TRIGGER IF NOT EXISTS documents_title_update AFTER UPDATE OF title ON documents
WHEN old.title IS NOT new.title BEGIN
    UPDATE slices_fts SET title = new.title
    WHERE rowid IN (SELECT id FROM slices WHERE document_id = new.id);
END;
"""


def resolve_path(db_path: str | Path | None = None) -> Path:
    """Explicit argument, then AGENTSEARCH_DB, then data/agentsearch.db."""
    return Path(db_path or os.environ.get("AGENTSEARCH_DB") or DEFAULT_DB_PATH)


@contextmanager
def connect(db_path: str | Path | None = None, *, write: bool = False, create: bool = False):
    """Yield a connection inside one transaction: commit on success, else roll back.

    A new connection per call, so it is safe to use from any thread.
    """
    path = resolve_path(db_path)
    if not create and not path.is_file():
        raise DatabaseNotInitializedError(
            f"No database at {path}. Call initialize_database() first."
        )
    connection = None
    try:
        connection = sqlite3.connect(path, timeout=BUSY_TIMEOUT_SECONDS, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        # IMMEDIATE takes the write lock up front, so two writers cannot both
        # read "not stored yet" and then collide.
        connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield connection
        connection.execute("COMMIT")
    except sqlite3.Error as error:
        raise DatabaseError(f"SQLite error on {path}: {error}") from error
    finally:
        if connection is not None:
            connection.close()  # closing rolls back anything uncommitted


def initialize_database(db_path: str | Path | None = None) -> Path:
    """Create the file, tables, index and triggers. Safe to call repeatedly."""
    path = resolve_path(db_path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(path, timeout=BUSY_TIMEOUT_SECONDS)
        try:
            connection.executescript(f"BEGIN IMMEDIATE;\n{SCHEMA}\nCOMMIT;")
        finally:
            connection.close()
    except (OSError, sqlite3.Error) as error:
        raise DatabaseError(f"Could not initialise database at {path}: {error}") from error
    return path
