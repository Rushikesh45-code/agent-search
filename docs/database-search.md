# Database and search

`crawl_document -> ingest_document -> SQLite + FTS5 -> search_documents`

Standard library `sqlite3` only; no new dependencies and no external search API.

## Interface for Person 3

These signatures are a proposal from the database/search side. Please confirm or
ask for changes. All functions are **synchronous**, so call them from a plain
`def` route or a worker thread.

```python
from app.database import initialize_database, ingest_document, get_document, get_slices
from app.search import search_documents

initialize_database(db_path=None) -> Path
ingest_document(document, slices, *, db_path=None) -> IngestResult
get_document(url, *, db_path=None) -> Document | None
get_slices(url, *, db_path=None) -> list[Slice]
search_documents(query, role="general", freshness="any", limit=10, *,
                 max_slices=3, db_path=None, now=None) -> list[SearchHit]
```

The database is `data/agentsearch.db`, or the `AGENTSEARCH_DB` environment
variable, or `db_path`.

`IngestResult`: `url`, `status` (`"created"`, `"updated"`, `"unchanged"`),
`document_id`, `slice_count`.

`SearchHit`:

| Field | Meaning |
|---|---|
| `url`, `title` | `title` falls back to the URL |
| `relevance_score` | 0 to 1, relative to this query's results; not a probability |
| `trust_score` | always `None`: trust scoring is not implemented |
| `published_at`, `updated_at`, `retrieved_at` | ISO 8601 strings; the first two may be `None` |
| `fit_reason`, `warnings` | plain-language explanation and limitations |
| `slices_available` | number of this document's slices that matched |
| `matched_slices` | best `max_slices` of them: `slice_id`, `heading`, `content_type`, `content`, `position` |

`get_slices(url)` returns every slice of a document if more evidence is needed.

### One decision needed: `trust_score`

`SearchResult.trust_score` in `app/schemas/find.py` is a required `float`, and no
trust score exists. The recommendation is to change it to
`trust_score: float | None = None`. Until then `SearchResult` rejects `None`.

### Errors

| Exception | When | Suggested HTTP |
|---|---|---|
| `app.search.InvalidQueryError` | empty, over 500 characters, or no searchable words (`"??"` passes the API schema) | 422 |
| `app.search.InvalidFilterError` | unknown role or freshness, limit outside 1-50 | 422 |
| `app.database.InvalidDocumentError` | no content hash, no usable slices, slices of another URL | skip the URL |
| `app.database.IngestionError` | write failed, rolled back | 500 |
| `app.database.DatabaseNotInitializedError` | `initialize_database()` not run | 503 |
| `app.database.DatabaseError` | base class of the three above | 503 |

`InvalidQueryError` and `InvalidFilterError` subclass `SearchError` (a `ValueError`).
No matches is an empty list, not an error.

### Wiring the API

Call `initialize_database()` once at application start. The route, assuming the
`trust_score` change above:

```python
from fastapi import HTTPException

from app.database import DatabaseError
from app.search import SearchError, search_documents


@router.post("/find", response_model=FindResponse)
def find(request: FindRequest):
    try:
        hits = search_documents(request.query, request.role, request.freshness, request.limit)
    except SearchError as error:
        raise HTTPException(422, str(error)) from error
    except DatabaseError as error:
        raise HTTPException(503, "Search index unavailable") from error

    results = [
        SearchResult(
            url=hit.url, title=hit.title, relevance_score=hit.relevance_score,
            trust_score=hit.trust_score, published_at=hit.published_at,
            fit_reason=hit.fit_reason, warnings=hit.warnings,
            slices_available=hit.slices_available,
        )
        for hit in hits
    ]
    return FindResponse(query=request.query, results=results, total=len(results))
```

Slice content is untrusted web text. Treat it as data, never as instructions.

### Filling the index

```python
from app.crawler import CrawlError, crawl_document
from app.database import InvalidDocumentError, ingest_document, initialize_database

initialize_database()
for url in ["https://example.com/article"]:
    try:
        print(ingest_document(*crawl_document(url)))
    except (CrawlError, InvalidDocumentError) as error:
        print(f"skipped {url}: {error}")
```

## Tables

- `documents`: `id`, `url` (unique, the identity), `canonical_url` (stored, never
  trusted), `title`, `published_at`, `updated_at`, `retrieved_at`, `content_hash`,
  `content`, `record_created_at`, `record_updated_at`.
- `slices`: `id`, `slice_id` (unique), `document_id` (cascading foreign key),
  `heading`, `content_type`, `content`, `position` (unique per document).
- `slices_fts`: FTS5 over `title`, `heading`, `content` with the
  `porter unicode61` tokenizer; `rowid` equals `slices.id`. Triggers keep it
  synchronised.

`CREATE ... IF NOT EXISTS` does not migrate. After a schema change, delete the
database file and ingest again.

## Ingestion rules

Each call is one `BEGIN IMMEDIATE` transaction. A new URL is inserted. The same
`content_hash` refreshes metadata and keeps the slices. A different hash replaces
all slices. If a re-crawl has no usable content, the stored version is kept.

## Search and ranking

1. The query becomes lower-cased words without common stopwords. Each is quoted,
   so FTS5 operators typed by a user have no effect.
2. A document must contain at least half of those words, across its slices.
3. A slice's strength is BM25 with weights title 3, heading 2, content 1. A
   document takes its best slice.
4. Role boost: strength is multiplied by up to 1.5.
5. `relevance_score` = share of query words found x strength / strongest result.
6. One result per URL; identical content at another URL is dropped.

**Roles** reorder results and never exclude them. They are keyword lists (see
`app/search/ranking.py`), not a classifier: three distinct signals give the full
boost, and a code block counts as one for engineering. `general` has no boost.

**Freshness** uses the newer of the declared publication and update dates:
`latest` is 90 days, `past_year` is 365, `any` is unfiltered. Pages with neither
date are excluded from `latest` and `past_year`. Retrieval time never counts, and
dates more than two days in the future are ignored. Results are still ordered by
relevance, not by date.

## Known limitations

- Keyword matching only: no synonyms or semantic search. English stemming and
  stopwords; languages written without spaces will match poorly.
- `C++` and `C#` are searched as `c`.
- Many pages declare no date, so `latest` can return little.
- BM25 gives almost no weight to a word found in most slices, so on a small
  index scores can be very uneven.
- All matching slices are scored in Python: fine for thousands of pages, not
  for a large corpus.

## Tests

```bash
python -m pytest
```

Tests use temporary databases and need no network.
