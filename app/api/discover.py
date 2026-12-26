"""Fetch pages with our own crawler and store them in the index."""

import logging
import time
from concurrent.futures import ThreadPoolExecutor, wait
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from app.crawler import (CrawlError, CrawlerConfig, Document, crawl_url,
                         create_slices, extract_document)
from app.crawler.extractor import content_hash
from app.crawler.links import extract_links
from app.database import InvalidDocumentError, get_document, ingest_document
from app.search.providers import you_search
from app.search.ranking import query_terms

log = logging.getLogger("uvicorn.error")

TRANSPORT = None  # replaced in tests
MAX_PAGES = 20
MAX_WEB_CRAWL = 8
BUDGET_SECONDS = 14.0
BENCHMARK_HOSTS = ".sites.hack.produck.dev"
CONTENT_TYPES = frozenset({"text/html", "application/xhtml+xml", "text/plain",
                           "text/markdown", "application/json"})


def _fetch(url: str):
    host = urlsplit(url).hostname or ""
    config = CrawlerConfig(
        content_types=CONTENT_TYPES, max_bytes=8_000_000, total_timeout=9.0,
        # The benchmark's own test sites can take faster requests than the open web.
        min_host_interval=0.1 if host.endswith(BENCHMARK_HOSTS) else 1.0,
    )
    return crawl_url(url, config, transport=TRANSPORT)


def index_page(page) -> Document | None:
    """Extract, slice and store one fetched page. None if nothing is readable."""
    if page.content_type in ("text/plain", "text/markdown", "application/json"):
        text = page.html.strip()
        document = Document(page.final_url, None, None, None, page.retrieved_at,
                            text, content_hash(text))
    else:
        document = extract_document(page.html, page.final_url, retrieved_at=page.retrieved_at)
    try:
        ingest_document(document, create_slices(document))
    except InvalidDocumentError:
        return None
    return document


def get_or_crawl(url: str) -> Document | None:
    """The stored document, else crawl it now. Raises CrawlError."""
    return get_document(url) or index_page(_fetch(url))


def _search_address(search_url: str, query: str) -> str:
    for marker in ("{query}", "{q}", "%7Bquery%7D", "%7Bq%7D"):
        if marker in search_url:
            return search_url.replace(marker, urlencode({"": query})[1:])
    parts = urlsplit(search_url)
    params = parse_qsl(parts.query, keep_blank_values=True)
    name = next((key for key, value in params if not value), "q")
    params = [(key, value) for key, value in params if key != name] + [(name, query)]
    return urlunsplit(parts._replace(query=urlencode(params)))


def search_site(search_url: str, query: str) -> list[Document]:
    """Ask the site's search, then crawl the pages it links to, in its order."""
    deadline = time.monotonic() + BUDGET_SECONDS
    terms = query_terms(query)
    links: dict[str, str] = {}
    # A strict site search may find nothing for a long question, so retry shorter.
    attempts = [query, " ".join(terms)] + sorted(terms, key=len, reverse=True)[:3]
    for attempt in dict.fromkeys(attempts):
        if len(links) >= 3 or time.monotonic() > deadline - 6:
            break
        address = _search_address(search_url, attempt)
        try:
            page = _fetch(address)
        except CrawlError as error:
            log.warning("search failed %s: %s", address, error)
            continue
        found = extract_links(page.html, page.final_url, page.content_type)
        log.info("search %s -> %s, %d links, starts: %r",
                 address, page.content_type, len(found), page.html[:300])
        for url, label in found:
            links.setdefault(url, label)
    if not links:
        return []

    def overlap(item):
        text = f"{item[0]} {item[1]}".lower()
        return sum(term in text for term in terms)

    chosen = [url for url, _ in sorted(links.items(), key=overlap, reverse=True)][:MAX_PAGES]
    pool = ThreadPoolExecutor(max_workers=6)
    futures = [pool.submit(_fetch, url) for url in chosen]
    done, _ = wait(futures, timeout=max(1.0, deadline - time.monotonic()))
    pool.shutdown(wait=False, cancel_futures=True)

    documents = []
    for url, future in zip(chosen, futures):
        if future not in done:
            continue
        try:
            document = index_page(future.result())
        except CrawlError as error:
            log.warning("skipped %s: %s", url, error)
            continue
        if document:
            documents.append(document)
    return documents


def discover_and_index(
    query: str,
    max_age_days: int | None = None,
    *,
    role: str | None = None,
    budget_seconds: float = 11.0,
    max_crawl: int = MAX_WEB_CRAWL,
) -> tuple[int, int, int]:
    """Discover open-web URLs via You.com and crawl/index new ones locally.

    Returns (discovered, crawled, indexed) counts. Never raises on provider or
    per-page crawl failures.
    """
    deadline = time.monotonic() + budget_seconds
    search_query = you_search.build_search_query(query, role)
    timeout = max(2.0, min(8.0, budget_seconds * 0.5))
    discovered = you_search.discover_urls(
        search_query,
        count=10,
        max_age_days=max_age_days,
        timeout=timeout,
    )
    if not discovered:
        return 0, 0, 0

    to_crawl: list[str] = []
    seen: set[str] = set()
    for item in discovered:
        if item.url in seen:
            continue
        seen.add(item.url)
        if get_document(item.url) is None:
            to_crawl.append(item.url)
        if len(to_crawl) >= max_crawl:
            break

    if not to_crawl or time.monotonic() >= deadline - 0.5:
        return len(discovered), 0, 0

    pool = ThreadPoolExecutor(max_workers=min(6, len(to_crawl)))
    futures = [pool.submit(_fetch, url) for url in to_crawl]
    done, _ = wait(futures, timeout=max(0.5, deadline - time.monotonic()))
    pool.shutdown(wait=False, cancel_futures=True)

    crawled = 0
    indexed = 0
    for url, future in zip(to_crawl, futures):
        if future not in done:
            continue
        try:
            page = future.result()
        except CrawlError as error:
            log.warning("web discovery skipped %s: %s", url, error)
            continue
        crawled += 1
        if index_page(page) is not None:
            indexed += 1
    log.info("web discovery q=%r -> discovered=%d crawled=%d indexed=%d",
             search_query[:100], len(discovered), crawled, indexed)
    return len(discovered), crawled, indexed
