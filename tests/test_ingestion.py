import sqlite3
from dataclasses import replace

import pytest

from app.database import (
    IngestionError,
    InvalidDocumentError,
    get_document,
    get_slices,
    ingest_document,
)
from tests.helpers import page

URL = "https://example.com/a"


def counts(path):
    with sqlite3.connect(path) as raw:
        return tuple(raw.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                     for table in ("documents", "slices", "slices_fts"))


def fts(path, term):
    with sqlite3.connect(path) as raw:
        return raw.execute("SELECT COUNT(*) FROM slices_fts WHERE slices_fts MATCH ?",
                           (term,)).fetchone()[0]


def test_new_then_repeated_ingestion(db):
    first = ingest_document(*page(URL, "# H\n\nApples grow."), db_path=db)
    again = ingest_document(*page(URL, "# H\n\nApples grow."), db_path=db)
    assert (first.status, again.status) == ("created", "unchanged")
    assert first.document_id == again.document_id
    assert counts(db) == (1, 1, 1)


def test_changed_content_replaces_slices_and_index(db):
    ingest_document(*page(URL, "# A\n\nApples.\n\n# B\n\nPears."), db_path=db)
    result = ingest_document(*page(URL, "# C\n\nMangoes."), db_path=db)
    assert (result.status, result.slice_count) == ("updated", 1)
    assert counts(db) == (1, 1, 1)
    assert (fts(db, "apples"), fts(db, "mangoes")) == (0, 1)


def test_unchanged_content_updates_metadata_and_indexed_title(db):
    ingest_document(*page(URL, "Body text.", title="Zebra"), db_path=db)
    result = ingest_document(*page(URL, "Body text.", title="Giraffe", published="2026-05-01"),
                             db_path=db)
    assert result.status == "unchanged"
    assert get_document(URL, db_path=db).published_at == "2026-05-01"
    assert (fts(db, "zebra"), fts(db, "giraffe")) == (0, 1)


def test_deleting_a_document_clears_the_index(db):
    ingest_document(*page(URL, "Apples."), db_path=db)
    with sqlite3.connect(db) as raw:
        raw.execute("PRAGMA foreign_keys = ON")
        raw.execute("DELETE FROM documents")
    assert counts(db) == (0, 0, 0)


def test_canonical_url_is_not_identity(db):
    for url in (URL, "https://other.example/b"):
        document, slices = page(url, f"Text for {url}")
        ingest_document(replace(document, canonical_url=URL), slices, db_path=db)
    assert counts(db)[0] == 2


@pytest.mark.parametrize("change", [
    lambda d, s: (replace(d, content_hash=None), s),
    lambda d, s: (replace(d, url=""), s),
    lambda d, s: (d, []),
    lambda d, s: (d, [replace(s[0], content="   ")]),
    lambda d, s: (d, [replace(s[0], document_url="https://example.com/other")]),
])
def test_unusable_input_is_rejected_and_old_version_kept(db, change):
    ingest_document(*page(URL, "Original."), db_path=db)
    with pytest.raises(InvalidDocumentError):
        ingest_document(*change(*page(URL, "Replacement.")), db_path=db)
    assert get_document(URL, db_path=db).content == "Original."
    assert counts(db) == (1, 1, 1)


@pytest.mark.parametrize("existing", [True, False])
def test_failed_write_rolls_everything_back(db, existing):
    if existing:
        ingest_document(*page(URL, "Original apples."), db_path=db)
    document, slices = page(URL, "Replacement mangoes.")
    broken = slices + [replace(slices[0], slice_id="other")]  # duplicate position
    with pytest.raises(IngestionError):
        ingest_document(document, broken, db_path=db)
    assert counts(db) == ((1, 1, 1) if existing else (0, 0, 0))
    assert fts(db, "mangoes") == 0
    assert fts(db, "apples") == int(existing)
