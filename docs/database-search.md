# Database, Search, and Discovery Architecture

AgentSearch stores documents and slices in SQLite and retrieves them using FTS5 with BM25 ranking. Everything in `app/database/` and `app/search/engine.py` uses Python's standard-library `sqlite3` only—no external vector DB, no semantic embeddings, and no external search API dependency.

```text
discover (site search or optional You.com URL discovery)
    -> crawler (fetch + HTML/PDF/XML/text extraction + create_slices)
    -> ingest_document (SQLite + FTS5 triggers)
    -> search_documents (FTS5 MATCH + BM25 + matched_terms)
    -> indexed_candidates / rank (/find)
```

## Database Module (`app/database/`)

All functions are synchronous (safe from plain `def` routes or worker threads; each call opens a connection inside a transaction):

```python
from app.database import initialize_database, ingest_document, get_document, get_slices

initialize_database(db_path=None) -> Path
ingest_document(document, slices, *, db_path=None) -> IngestResult
get_document(url, *, db_path=None) -> Document | None
get_slices(url, *, db_path=None) -> list[Slice]
```

Database path resolution (`resolve_path()`): explicit `db_path` argument → `AGENTSEARCH_DB` environment variable → `data/agentsearch.db`. `initialize_database()` is called automatically during FastAPI lifespan startup (`app/main.py`).

### Schema (`app/database/connection.py`)

- `documents`: `id`, `url` (`UNIQUE`, identity), `canonical_url` (stored, never identity), `title`, `published_at`, `updated_at`, `retrieved_at`, `content_hash` (`NOT NULL`), `content`, `record_created_at`, `record_updated_at`. Indexed on `content_hash`.
- `slices`: `id`, `slice_id` (`UNIQUE`), `document_id` (`REFERENCES documents(id) ON DELETE CASCADE`), `heading`, `content_type`, `content`, `position` (`UNIQUE (document_id, position)`).
- `slices_fts`: FTS5 virtual table over `(title, heading, content)` using `tokenize = 'porter unicode61'`, with `rowid` equal to `slices.id`. Triggers (`slices_after_insert`, `slices_after_delete`, `slices_after_update`, `documents_title_update`) keep the index synchronized automatically.

`CREATE ... IF NOT EXISTS` does not migrate schemas; after schema changes, delete the DB file and re-index.

### Ingestion Rules (`app/database/repository.py`)

- Runs inside a single `BEGIN IMMEDIATE` transaction.
- **New URL:** inserts document and slices (`status="created"`).
- **Same `content_hash`:** refreshes metadata and keeps existing slices (`status="unchanged"`).
- **Different `content_hash`:** replaces all slices (`status="updated"`), updating `slices_fts` via triggers.
- Invalid input (missing URL, `content_hash`, `retrieved_at`, no non-empty slices, or mismatched `document_url`) raises `InvalidDocumentError` without altering existing rows.

## Search Engine (`app/search/engine.py`)

```python
from app.search import search_documents

search_documents(
    query, role="general", freshness="any", limit=10,
    *, max_slices=3, db_path=None, now=None,
) -> list[SearchHit]
```

### `SearchHit` fields

| Field | Description |
|---|---|
| `url`, `title` | `title` falls back to `url`. |
| `relevance_score` | `0..1`, relative to the strongest result for this query. |
| `published_at`, `updated_at`, `retrieved_at` | ISO 8601 strings; first two may be `None`. |
| `fit_reason`, `warnings` | Plain-language match explanation and warnings. |
| `slices_available` | Number of matching slices for this document. |
| `matched_slices` | Top `max_slices` `SliceHit` items (`slice_id`, `heading`, `content_type`, `content`, `position`). |
| `trust_score` | Always `None` here; heuristic trust scoring lives in `app/api/ranking.py`. |
| `matched_terms` | Tuple of query terms matched by FTS5 stemming (prevents `rank()` from dropping valid Porter-stemmed hits). |

### Retrieval and scoring pipeline

1. **Query tokenization (`app/search/ranking.py`):** lower-cases, removes common stopwords (preserving them if the query is stopwords-only), caps at `32` terms, and quotes every term so user input is never interpreted as FTS5 syntax.
2. **Term coverage:** a document must contain at least `ceil(term_count / 2)` query terms across its matching slices.
3. **Freshness filter (`app/search/filters.py`):** uses the newer of declared `published_at`/`updated_at` (ignoring dates > 2 days in the future and never using `retrieved_at`). `latest` = 90 days, `past_year` = 365 days, `any` = unfiltered.
4. **BM25 strength:** weighted across `slices_fts` columns: title `3.0`, heading `2.0`, content `1.0`. Each document takes its strongest matching slice.
5. **Role boost:** for `engineering`, `security`, or `sales`, matching keyword-list signals (plus code blocks for `engineering`) multiply strength by up to `1.5×`. `general` applies no boost.
6. **Deduplication:** one result per URL and per `content_hash`.

## API Ranking Layer (`app/api/ranking.py`)

`POST /find` converts candidate documents into `agent-search/1` results:
- `indexed_candidates(query)` searches FTS5 with the full query and (if fewer than 10 URLs are found) retries up to 8 individual `query_terms(query)`, returning `(documents, matched_by_url)`.
- `rank(documents, query, role, max_age_days, *, indexed_terms=None)` unions exact/plural-stripped `words()` matches with `indexed_terms` so FTS5 Porter-stemmed hits (e.g., `documented` ↔ `documentation`, `libraries` ↔ `library`) are preserved, while live `source.search_url` crawls (`indexed_terms=None`) remain strictly filtered.
- **Signals:** exact coverage, title overlap bonus, free-text role word overlap, incoming-order tie-breaker, injection penalty (`-0.3` score, `-0.4` trust), affiliate-disclosure penalty (`-0.45` score, `-0.15` trust), and empirical-evidence boost (`+0.35` Markdown table, `+0.25` methodology/unpaid signals when the query asks for tests/benchmarks/data).

## Optional Discovery Provider (`app/search/providers/you_search.py`)

- **Role:** Optional external URL discovery only—used exclusively when `source` is `null` and `YDC_API_KEY` is set.
- **Endpoint:** `POST https://ydc-index.io/v1/search` with `X-API-Key`, `count: 10`, `extraction: {"extraction_mode": "highlights"}`, optional mapped `freshness`, `trust_env=False`, `follow_redirects=False`.
- **Safety & resilience:** Validates and normalizes HTTP(S) URLs (rejecting credentials, control chars, `localhost`, private/multicast IPs), streams responses with a `2 MB` cap, caches identical `(query, count, freshness)` lookups in memory for `300 s` (max `256` entries), and returns `[]` cleanly on missing key, HTTP errors, timeouts, or malformed JSON without logging credentials.
- **Boundary:** Discovered URLs are always fetched by AgentSearch's own crawler, extracted locally, and indexed in SQLite/FTS5; You.com highlights are never stored as evidence.

## Known Limitations

- **Keyword & stemming only:** No semantic, dense, or vector search; non-space-delimited languages match poorly.
- **Punctuation tokenization:** Symbols like `C++` and `C#` tokenize as `c`.
- **Small-corpus BM25:** Terms present in most slices carry low IDF weight, so scores on small indexes can be uneven.
- **Stemmed-only snippets:** `_why()` and title bonus in `app/api/ranking.py` still use `words()` (trailing-`s` stripping), so a stemmed-only match falls back to the first passage for its `why` excerpt.
- **Undated pages & freshness:** Pages without a declared publication/update date are excluded whenever `freshness.max_age_days` is set.
- **In-memory Python scoring:** Suitable for thousands of pages, not web-scale corpora.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_database.py tests/test_ingestion.py tests/test_search.py tests/test_you_search.py
```

All tests use temporary databases and mocked HTTP transports (no network or API key required).
