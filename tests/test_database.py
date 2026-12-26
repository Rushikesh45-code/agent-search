import sqlite3

import pytest

from app.database import (
    DatabaseError,
    DatabaseNotInitializedError,
    get_document,
    get_slices,
    ingest_document,
    initialize_database,
)
from tests.helpers import page

URL = "https://example.com/a"


def test_initialize_creates_tables_and_is_repeatable(tmp_path):
    path = initialize_database(tmp_path / "nested" / "x.db")
    ingest_document(*page(URL, "Hello world."), db_path=path)
    initialize_database(path)
    with sqlite3.connect(path) as raw:
        names = {row[0] for row in raw.execute("SELECT name FROM sqlite_master")}
    assert {"documents", "slices", "slices_fts"} <= names
    assert get_document(URL, db_path=path) is not None


def test_round_trip(db):
    document, slices = page(URL, "# One\n\nAlpha.\n\n# Two\n\nBeta.", published="2026-01-01")
    ingest_document(document, slices, db_path=db)
    assert get_document(URL, db_path=db) == document
    assert get_slices(URL, db_path=db) == slices


def test_missing_document(db):
    assert get_document("https://example.com/none", db_path=db) is None
    assert get_slices("https://example.com/none", db_path=db) == []


def test_environment_variable_sets_path(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTSEARCH_DB", str(tmp_path / "env.db"))
    assert initialize_database() == tmp_path / "env.db"


def test_uninitialized_database_is_not_created_by_reads(tmp_path):
    with pytest.raises(DatabaseNotInitializedError):
        get_document(URL, db_path=tmp_path / "no.db")
    assert not (tmp_path / "no.db").exists()


def test_corrupt_file_raises_database_error(tmp_path):
    path = tmp_path / "bad.db"
    path.write_bytes(b"not a database" * 100)
    with pytest.raises(DatabaseError):
        get_document(URL, db_path=path)
    with pytest.raises(DatabaseError):
        initialize_database(path)
