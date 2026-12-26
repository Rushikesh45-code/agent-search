# Crawler and content extraction

`URL -> crawl_url -> extract_document -> create_slices -> your database/indexer`

No FastAPI startup, no database access.

## Usage (Person 2)

```python
from app.crawler import CrawlError, crawl_document

try:
    document, slices = crawl_document("https://example.com/article")
except CrawlError as error:
    ...  # log it and skip this URL

if document.content_hash:          # None means nothing readable was found
    store(document.to_dict(), [item.to_dict() for item in slices])
```

The calls are synchronous. Use them from a plain `def` route or a worker thread,
not directly inside `async def`.

## Public functions

| Function | Returns |
|---|---|
| `crawl_url(url, config=None, transport=None)` | `FetchResult` |
| `extract_document(html, url, retrieved_at=None)` | `Document` |
| `create_slices(document, max_chars=1500, overlap=150)` | `list[Slice]` |
| `crawl_document(url, config=None)` | `(Document, list[Slice])` |

Errors all subclass `CrawlError`: `InvalidURLError`, `BlockedDestinationError`,
`RobotsDisallowedError`, `FetchError` (with `FetchTimeoutError` and
`HTTPStatusError`), `ResponseTooLargeError`, `UnsupportedContentError`.

## Storage notes

- `document.url` is the URL after redirects. Use it as the key.
- `canonical_url` is whatever the page claims. Do not treat it as identity
  without checking that it is on the same site.
- `title`, `published_at` and `updated_at` can be `None`. Dates are declared by
  the page and are not verified. Some have no timezone.
- `retrieved_at` is UTC.
- `slice_id` stays the same while the URL, position and content stay the same.
  When a page changes, replace all of its slices.
- Page content is untrusted. Anything that passes it to an AI agent should treat
  it as data, not instructions.

## Safety measures

- http and https only, ports 80 and 443, no credentials in URLs.
- Every resolved address must be public, and the connection goes to the address
  that was checked. Each redirect is checked again.
- Environment proxies are ignored, so the check cannot be bypassed by one.
- 5s connect, 10s read, 30s total; 2 MB decompressed limit; 5 redirects.
- robots.txt is honoured, including `*`, `$` and `Crawl-delay` up to 10s.
  If it cannot be read (network error, 401, 403, 429, 5xx) the page is skipped.
- At least 1s between requests to one host, within one process. No retries.
- No JavaScript is executed. No cookies or logins.

## Limitations

- Pages that need JavaScript to render will give little or no content.
- It fetches one supplied URL. It does not discover links.
- The rate limit and robots cache are in memory, per process.
- DNS lookups have no timeout of their own.
- `noindex` directives and `X-Robots-Tag` are not read.
- A single-line `<pre>` becomes inline code, so that slice is typed `text`.
  Lines starting with `#` in an unfenced preformatted block can be read as headings.
- Behind a mandatory outbound proxy the fetcher cannot connect.
- There is no content-hash lookup here; deduplication belongs to storage.

## Tests

From the repository root:

```bash
python -m pytest tests/crawler
```

DNS and HTTP are mocked, so no internet access is needed.
