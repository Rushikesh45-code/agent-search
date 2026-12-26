# API Contract (`agent-search/1`)

Start the server with:

```powershell
.\.venv\Scripts\python.exe server.py --port 8787
```

The FastAPI app ([app/main.py](../app/main.py), [app/api/find.py](../app/api/find.py)) serves `POST /find`, `POST /inspect`, `POST /open`, and `GET /health` over HTTP with no redirects.

## General Rules

- **Response size limits:**
  - `/find`: `65,536` bytes (trailing results are dropped if exceeded).
  - `/inspect`: `65,536` bytes (trailing outline slices are dropped if exceeded).
  - `/open`: `262,144` bytes (content is truncated and a `partial` warning is added if exceeded).
- **Optional `account` field:** Accepted on `/find`, `/inspect`, and `/open` as `{ username, password, login_url, cookie }` (string fields, defaulting to `""`). `Account.__repr__` masks all fields as `Account(***)` and request logs record only `acct=True/False`—credentials are never logged. Authenticated login flows are **not** yet implemented.
- **Unknown request fields:** Ignored by Pydantic (e.g., `contract: "agent-search/1"`).
- **Error shape:** All error responses follow:
  ```json
  {
    "error": {
      "code": "unsupported | blocked | not_found | internal",
      "message": "..."
    }
  }
  ```
  - `unsupported` (`400` / `422`): request validation errors, invalid URLs, unsupported content types/encodings.
  - `blocked` (`403`): SSRF private/non-public destination, `robots.txt` disallow/unreadable, or upstream HTTP `401`/`403`.
  - `not_found` (`404`): missing URL content, unknown `slice_id`, or other crawl/fetch failures.
  - `internal` (`500`): unhandled server exceptions.
- **Warnings shape (`/inspect` and `/open`):** Array of `{ "code": "...", "detail": "..." }` objects (`detail` ≤ 300 characters):
  - `login_required`: HTTP `200` page matches sign-in wall patterns (e.g., `"Sign in to continue"`).
  - `injection`: content matches indirect prompt-injection patterns.
  - `partial`: PDF text was truncated by page, character, or time limits, or `/open` content exceeded 256 KiB.
  - `other`: page declares no publication or update date.

---

## `GET /health`

Returns service readiness:

```json
{
  "status": "healthy",
  "service": "AgentSearch"
}
```

---

## `POST /find`

### Request

```json
{
  "contract": "agent-search/1",
  "query": "Python virtual environments",
  "role": null,
  "freshness": null
}
```

| Field | Type | Rules |
|---|---|---|
| `query` | `string` | Required, `1–2000` characters. |
| `role` | `string \| null` | Optional free-text role (`≤ 1000` chars). Used to boost matching terms during ranking (and appended briefly for short general You.com discovery queries). |
| `freshness` | `object \| null` | Optional `{ "max_age_days": int }` (`> 0`). Excludes pages without a declared publication/update date or older than `max_age_days`. |
| `source` | `object \| null` | Optional `{ "search_url": string }` (`≤ 2000` chars) for site-specific discovery. |
| `account` | `object \| null` | Optional; accepted and never logged (login execution not implemented). |

### Discovery behavior

- **When `source.search_url` is provided:** Calls `discover.search_site(search_url, query)` (`?q=` or `{query}`/`{q}` placeholder; HTML and JSON links; same host or sibling `*.sites.hack.produck.dev` hosts), crawls up to `20` pages round-robin across hosts within a `14 s` budget, indexes them into SQLite/FTS5, and ranks them locally. You.com is **not** called.
- **When `source` is `null`:** Calls `discover.discover_and_index(query, max_age_days, role=role)` (which uses You.com only when `YDC_API_KEY` is set, skips already-indexed URLs, crawls up to `8` new URLs via AgentSearch's own crawler within a shared `14 s` budget, and indexes them into SQLite/FTS5), then queries and ranks locally using `indexed_candidates(query)` and `rank()`.
- **When `YDC_API_KEY` is unset or You.com fails:** Gracefully falls back to local-only FTS5 search without crashing.

### Response

Up to `10` results, best first (empty array `[]` when nothing matches):

```json
{
  "results": [
    {
      "url": "https://docs.python.org/3/tutorial/venv.html",
      "title": "12. Virtual Environments and Packages",
      "date": null,
      "trust": 0.6,
      "why": "Matches 2/2 query words. Virtual Environments and Packages"
    }
  ]
}
```

- `date`: `YYYY-MM-DD` (newest believable declared `published_at`/`updated_at`) or `null`. Retrieval time is never used.
- `trust`: Heuristic float clamped to `[0, 1]` (`0.5` base, `+0.1` HTTPS, `+0.2` declared date, `-0.4` injection pattern, `-0.15` affiliate disclosure).
- `why`: Match count plus highest-overlap passage, truncated to `300` characters.

---

## `POST /inspect`

Loads a page from SQLite (or crawls, extracts, slices, and stores it on demand) and returns up to `200` slices ordered by query-term overlap then reading order.

### Request

```json
{
  "contract": "agent-search/1",
  "url": "https://docs.python.org/3/tutorial/venv.html",
  "query": "virtual environments"
}
```

### Response

```json
{
  "outline": [
    {
      "slice_id": "54f44b81b4beba1c",
      "kind": "section",
      "title": "12.1. Introduction: Python applications will often use packages...",
      "tokens": 314
    }
  ],
  "warnings": [
    {
      "code": "other",
      "detail": "The page declares no publication or update date."
    }
  ]
}
```

- `kind`: Mapped to `"table"` (pure table slices or `mixed` slices containing a Markdown table separator) or `"section"`. (`"chart"` detection is not implemented.)
- `tokens`: Estimated as `max(1, len(content) // 4)`.

---

## `POST /open`

Returns the exact content of a slice previously returned by `/inspect` for the same URL.

### Request

```json
{
  "contract": "agent-search/1",
  "url": "https://docs.python.org/3/tutorial/venv.html",
  "slice_id": "54f44b81b4beba1c"
}
```

### Response

```json
{
  "slice_id": "54f44b81b4beba1c",
  "kind": "section",
  "content": "...",
  "date": null,
  "warnings": [
    {
      "code": "other",
      "detail": "The page declares no publication or update date."
    }
  ]
}
```

---

## Known Limitations

- `search_url` format assumes `?q=` or `{query}`/`{q}` placeholders; HTML and JSON link extraction only.
- Site crawling follows one level of links (up to `20` pages); no pagination, forms, JavaScript execution, or login sessions.
- `account` credentials are accepted safely but not used to authenticate requests.
- `kind: "chart"` detection is not implemented.
- Prompt-injection and login-wall detection are regex heuristics, not classifiers.
- `trust` is a simple heuristic, not a factual verification score.
- `tokens` is estimated as `characters / 4`.
- `YDC_API_KEY` discovery is optional; when a discovered URL cannot be fetched directly, You.com highlights are **not** indexed as evidence.
