"""Optional You.com Web Search API discovery provider (URLs + metadata only).

Endpoint: POST https://ydc-index.io/v1/search
Auth: X-API-Key header read from YDC_API_KEY.

This module never replaces the local SQLite FTS5 index, crawler, or ranker.
Any failure (missing key, HTTP error, timeout, bad JSON) logs a safe message
without credentials and returns an empty list.
"""

from dataclasses import dataclass
import ipaddress
import json
import logging
import os
import re
import threading
import time
from urllib.parse import urlsplit, urlunsplit

import httpx

log = logging.getLogger("uvicorn.error")

ENDPOINT = "https://ydc-index.io/v1/search"
DEFAULT_COUNT = 10
DEFAULT_TIMEOUT = 8.0
CACHE_TTL_SECONDS = 300.0
MAX_CACHE_ENTRIES = 256
MAX_URL_LENGTH = 2048
MAX_RESPONSE_BYTES = 2_000_000

TRANSPORT: httpx.BaseTransport | None = None  # replaced in tests

_EXACT_QUERY_HINT = re.compile(r'["\']|\b\d{4}\b|\b10-K\b|\bU\.S\.\b|\bF\.\d+d\b', re.IGNORECASE)
_cache_lock = threading.Lock()
_cache: dict[tuple[str, int, str | None], tuple[float, list["DiscoveredResult"]]] = {}


@dataclass(frozen=True)
class DiscoveredResult:
    """One URL discovered by You.com before local crawling and indexing."""

    url: str
    title: str
    description: str
    page_age: str | None = None
    highlights: tuple[str, ...] = ()


def clear_cache() -> None:
    """Clear the in-memory query cache (used by tests)."""
    with _cache_lock:
        _cache.clear()


def freshness_param(max_age_days: int | None) -> str | None:
    """Map max_age_days to a You.com freshness value."""
    if max_age_days is None:
        return None
    if max_age_days <= 1:
        return "day"
    if max_age_days <= 7:
        return "week"
    if max_age_days <= 31:
        return "month"
    if max_age_days <= 365:
        return "year"
    return None


def build_search_query(query: str, role: str | None = None) -> str:
    """Preserve exact queries; append brief role context only when safe."""
    cleaned = " ".join((query or "").split())
    if not cleaned or not role:
        return cleaned
    # Keep quoted, dated, financial, legal, or long queries verbatim.
    if len(cleaned) > 60 or _EXACT_QUERY_HINT.search(cleaned):
        return cleaned
    role_clean = " ".join(role.split())
    if not role_clean or len(role_clean) > 40:
        return cleaned
    existing = set(re.findall(r"[^\W_]+", cleaned.lower()))
    extra = [w for w in re.findall(r"[^\W_]+", role_clean) if w.lower() not in existing][:3]
    return f"{cleaned} {' '.join(extra)}" if extra else cleaned


def _normalize_url(raw: object) -> str | None:
    """Return a normalized public HTTP(S) URL string, or None if unsafe/invalid."""
    if not isinstance(raw, str):
        return None
    candidate = raw.strip()
    if not candidate or len(candidate) > MAX_URL_LENGTH:
        return None
    if "\\" in candidate or any(ord(ch) <= 32 or ord(ch) == 127 for ch in candidate):
        return None
    try:
        parts = urlsplit(candidate)
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return None
    if parts.username is not None or parts.password is not None:
        return None
    host = parts.hostname.lower()
    if host == "localhost" or host.endswith(".localhost"):
        return None
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        ip = None
    if ip is not None and (not ip.is_global or ip.is_multicast):
        return None
    normalized = urlunsplit((parts.scheme.lower(), parts.netloc, parts.path or "/", parts.query, ""))
    return normalized


def _parse_web_results(payload: object) -> list[DiscoveredResult]:
    if not isinstance(payload, dict):
        return []
    results = payload.get("results")
    if not isinstance(results, dict):
        return []
    web = results.get("web")
    if not isinstance(web, list):
        return []

    discovered: list[DiscoveredResult] = []
    seen: set[str] = set()
    for item in web:
        if not isinstance(item, dict):
            continue
        url = _normalize_url(item.get("url"))
        if not url or url in seen:
            continue
        seen.add(url)
        title = str(item.get("title") or "").strip()[:300]
        description = str(item.get("description") or "").strip()[:1000]
        page_age = item.get("page_age") if isinstance(item.get("page_age"), str) else None
        raw_highlights: list[str] = []
        contents = item.get("contents")
        if isinstance(contents, dict) and isinstance(contents.get("highlights"), list):
            raw_highlights = [str(h) for h in contents["highlights"] if isinstance(h, str)]
        elif isinstance(item.get("snippets"), list):
            raw_highlights = [str(s) for s in item["snippets"] if isinstance(s, str)]
        discovered.append(DiscoveredResult(
            url=url,
            title=title,
            description=description,
            page_age=page_age,
            highlights=tuple(raw_highlights[:5]),
        ))
    return discovered


def discover_urls(
    query: str,
    *,
    count: int = DEFAULT_COUNT,
    max_age_days: int | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    transport: httpx.BaseTransport | None = None,
) -> list[DiscoveredResult]:
    """Discover candidate URLs from You.com. Returns [] on missing key or any failure."""
    api_key = os.environ.get("YDC_API_KEY", "").strip()
    if not api_key:
        return []
    cleaned = " ".join((query or "").split())
    if not cleaned:
        return []

    safe_count = max(1, min(20, int(count)))
    freshness = freshness_param(max_age_days)
    cache_key = (cleaned.lower(), safe_count, freshness)

    now = time.monotonic()
    with _cache_lock:
        cached = _cache.get(cache_key)
        if cached and cached[0] > now:
            return cached[1]

    body: dict[str, object] = {
        "query": cleaned[:500],
        "count": safe_count,
        "extraction": {"extraction_mode": "highlights"},
    }
    if freshness:
        body["freshness"] = freshness

    active_transport = transport if transport is not None else TRANSPORT
    client_timeout = httpx.Timeout(timeout, connect=min(4.0, timeout))
    headers = {
        "X-API-Key": api_key,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }

    try:
        with httpx.Client(
            transport=active_transport,
            timeout=client_timeout,
            trust_env=False,
            follow_redirects=False,
        ) as client:
            with client.stream("POST", ENDPOINT, headers=headers, json=body) as response:
                status_code = response.status_code
                if status_code != 200:
                    log.warning("you_search returned HTTP %d", status_code)
                    return []
                chunks = bytearray()
                for chunk in response.iter_bytes():
                    chunks += chunk
                    if len(chunks) > MAX_RESPONSE_BYTES:
                        log.warning("you_search response exceeded %d bytes", MAX_RESPONSE_BYTES)
                        return []
                raw_body = bytes(chunks)
    except httpx.TimeoutException:
        log.warning("you_search timed out after %.1fs", timeout)
        return []
    except httpx.HTTPError as error:
        log.warning("you_search request failed: %s", type(error).__name__)
        return []

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        log.warning("you_search returned malformed JSON")
        return []

    discovered = _parse_web_results(payload)
    with _cache_lock:
        if len(_cache) >= MAX_CACHE_ENTRIES:
            expired = [k for k, (exp, _) in _cache.items() if exp <= now]
            for k in expired:
                _cache.pop(k, None)
            if len(_cache) >= MAX_CACHE_ENTRIES:
                _cache.pop(next(iter(_cache)), None)
        _cache[cache_key] = (now + CACHE_TTL_SECONDS, discovered)
    log.info("you_search discovered %d URLs for q=%r", len(discovered), cleaned[:100])
    return discovered
