# Crawler and Content Extraction

`URL -> crawl_url -> extract_* -> create_slices -> SQLite/FTS5`

Synchronous library modules with no FastAPI startup and no database access. Call them from a plain `def` route or worker thread, not directly inside `async def`.

## Modules and Public Functions

| Module | Function | Returns |
|---|---|---|
| `app.crawler.fetcher` | `crawl_url(url, config=None, transport=None, *, deadline=None)` | `FetchResult` |
| `app.crawler.extractor` | `extract_document(html, url, retrieved_at=None)` | `Document` |
| `app.crawler.pdf_extractor` | `extract_pdf_document(raw_bytes, url, retrieved_at=None, *, max_bytes=8_000_000, max_pages=25, max_seconds=4.0)` | `Document` |
| `app.crawler.xml_extractor` | `extract_xml_document(raw_text_or_bytes, url, retrieved_at=None, *, max_bytes=8_000_000, max_depth=64)` | `Document` |
| `app.crawler.slicer` | `create_slices(document, max_chars=1500, overlap=150)` | `list[Slice]` |
| `app.crawler` | `crawl_document(url, config=None)` | `(Document, list[Slice])` |
| `app.crawler.links` | `extract_links(body, base_url, content_type="text/html")` | `list[tuple[str, str]]` |

All fetch failures subclass `CrawlError`: `InvalidURLError`, `BlockedDestinationError`, `RobotsDisallowedError`, `FetchError` (`FetchTimeoutError`, `HTTPStatusError`), `ResponseTooLargeError`, and `UnsupportedContentError`.

### Usage

```python
from app.crawler import CrawlError, crawl_document

try:
    document, slices = crawl_document("https://example.com/article")
except CrawlError as error:
    ...  # log and skip

if document.content_hash:  # None means nothing readable was extracted
    ...  # pass (document, slices) to app.database.ingest_document
```

## Supported Content Types

In `app/api/discover.py`, `CONTENT_TYPES` enables:
- **HTML / XHTML** (`text/html`, `application/xhtml+xml`): extracted with `trafilatura` (Markdown output with tables enabled), falling back to BeautifulSoup block extraction.
- **PDF** (`application/pdf`): preserved as `FetchResult.raw_bytes` and extracted page-by-page with `pymupdf` (`## Page N` headings). Bounded to `8 MB`, `25` pages, `4.0 s` extraction time (or remaining shared deadline), and `200,000` characters. Encrypted, empty, malformed, and oversized PDFs return an empty `Document` (`content_hash=None`). Truncated PDFs append a marker that causes `/inspect` and `/open` to emit a `partial` warning.
- **XML** (`application/xml`, `text/xml`): extracted safely with `lxml` (`resolve_entities=False`, `no_network=True`, `load_dtd=False`, `dtd_validation=False`, `huge_tree=False`, `recover=False`, `collect_ids=False`), plus a post-parse `docinfo.internalDTD` / `externalDTD` / `doctype` rejection covering UTF-8, UTF-16, and UTF-32 payloads. Traversal is iterative with `MAX_XML_DEPTH = 64` (no `RecursionError`), `8 MB` input cap, and `200,000` char output cap. Heading-like tags (`title`, `name`, `heading`, `subject`, `label`, `caption`) map to Markdown headings.
- **Plain text / Markdown / JSON** (`text/plain`, `text/markdown`, `application/json`): stored directly as trimmed text.

## Configuration and User-Agent

`CrawlerConfig` (`app/crawler/config.py`):

- `user_agent`: reads optional `AGENTSEARCH_USER_AGENT`, strips CR/LF and control characters (`\x00-\x1f`, `\x7f`), and falls back to `AgentSearchBot/0.1 (+https://github.com/Rushikesh45-code/agent-search)`. To satisfy SEC EDGAR's Fair Access format, set `AGENTSEARCH_USER_AGENT="AgentSearch contact@example.com"` locally (no personal email is hardcoded in source code).
- `robots_agent`: derived from the first product token of `user_agent` when not set explicitly.
- Default limits: `connect_timeout=5.0 s`, `read_timeout=10.0 s`, `total_timeout=30.0 s`, `max_bytes=2_000_000` (overridden to `8_000_000` and `total_timeout <= 9.0 s` in `app/api/discover.py`), `max_redirects=5`, `allowed_ports={80, 443}`, `min_host_interval=1.0 s` (`0.1 s` for `.sites.hack.produck.dev`), `max_crawl_delay=10.0 s`, `respect_robots=True`.

## Host Scheduling and Shared Deadlines (`app/api/discover.py`)

- **Shared deadline:** `discover_and_index()` allocates `WEB_BUDGET_SECONDS = 14.0 s` across You.com discovery (capped at `6.0 s`, reserving `3.0 s` for crawling), HTTP fetches (`crawl_url(..., deadline=deadline)` clamps connect/read timeouts to remaining time), and PDF extraction (`index_page(..., deadline=deadline)` skips extraction when `<= 0.1 s` remains).
- **Round-robin host scheduling:** `schedule_by_host()` deduplicates URLs, groups them by lowercase hostname, and interleaves URLs across hosts (`max_crawl=8` for open-web, `MAX_PAGES=20` for site search).
- **Rolling pool & failure cutoff:** `_crawl_batch()` runs up to `MAX_CONCURRENCY = 6` workers and skips remaining queued URLs from any host after `MAX_HOST_FAILURES = 2` failures within a batch.
- **Observability:** Logs `discovery_ms`, `crawl_ms`, `discovered`, `scheduled`, `fetched`, `indexed`, `skipped`, `pdf_failures`, `xml_failures`, `host_failures`, and `deadline_hit` without logging secrets or headers.

## Safety Measures

- Only `http`/`https` on ports `80`/`443`; no URL credentials, backslashes, or control characters.
- DNS resolution checks every returned address is global and non-multicast (rejects loopback, private, link-local, IPv4-mapped private, and `64:ff9b::/96` / `2002::/16` tunnels); connects directly to the validated IP with `sni_hostname` and `trust_env=False`. Redirects are re-validated on every hop.
- Decompressed body size is capped during streaming (guards against zip bombs).
- `robots.txt` is cached in memory for 1 hour and enforced fail-closed (network error, `401`, `403`, `429`, `5xx`, or oversized `robots.txt` raises `RobotsDisallowedError`).
- Rate-limit slots are reserved per host before issuing requests so failed/timed-out attempts do not cause request bursts.
- Page content is untrusted data.

## Storage Notes

- `document.url` is the post-redirect `final_url` and serves as the document key.
- `canonical_url` is untrusted page metadata and is not used as identity.
- `published_at` and `updated_at` are only populated from declared meta tags or top-level JSON-LD; unparseable dates remain `None`.
- `slice_id` is `sha256(f"{url}\n{position}\n{content}")[:16]`.

## Limitations

- No JavaScript execution, cookies, forms, or authenticated sessions.
- The `14 s` deadline is a **soft budget**: synchronous Python worker threads blocked inside `socket.getaddrinfo()` (no OS timeout in Python) or a single MuPDF `doc[index].get_text()` call cannot be forcibly terminated and continue until completion after `pool.shutdown(wait=False, cancel_futures=True)`.
- `max_host_failures = 2` can allow up to 2 concurrent requests to the same failing host before the cutoff trips.
- PDFs truncated by limits append a text marker into `Document.content`, which can add minor noise to BM25 scoring on truncated documents.
- `robots.txt` cache and per-host rate-limit slots are in-memory and per-process.
- `noindex` directives and `X-Robots-Tag` headers are not read.
- Sites blocking cloud/VPN IPs or returning `403` on `robots.txt` (including `www.sec.gov` without a valid contact `User-Agent`) are skipped safely—restrictions are never bypassed.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest tests/crawler tests/test_crawl_phase1.py
```

All DNS, HTTP, PDF, and XML tests run offline without network access.
