"""Fetch pages with our own crawler and store them in the index."""

from collections import OrderedDict, deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import logging
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from app.crawler import (CrawlError, CrawlerConfig, Document, crawl_url,
                         create_slices, extract_document)
from app.crawler.extractor import content_hash
from app.crawler.links import extract_links
from app.crawler.pdf_extractor import MAX_PDF_SECONDS, extract_pdf_document
from app.crawler.xml_extractor import extract_xml_document
from app.database import InvalidDocumentError, get_document, ingest_document
from app.search.providers import you_search
from app.search.ranking import query_terms

log = logging.getLogger("uvicorn.error")

TRANSPORT = None  # replaced in tests
MAX_PAGES = 20
MAX_WEB_CRAWL = 8
MAX_CONCURRENCY = 6
MAX_HOST_FAILURES = 2
BUDGET_SECONDS = 14.0
WEB_BUDGET_SECONDS = 14.0
MIN_CRAWL_RESERVE_SECONDS = 3.0
MAX_DISCOVERY_TIMEOUT_SECONDS = 6.0
BENCHMARK_HOSTS = ".sites.hack.produck.dev"
CONTENT_TYPES = frozenset({
    "text/html",
    "application/xhtml+xml",
    "text/plain",
    "text/markdown",
    "application/json",
    "application/pdf",
    "application/xml",
    "text/xml",
})


def _host_key(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def schedule_by_host(urls: list[str], max_urls: int) -> list[str]:
    """Interleave deduplicated URLs round-robin across hosts with a bounded cap."""
    if max_urls <= 0 or not urls:
        return []
    queues: OrderedDict[str, deque[str]] = OrderedDict()
    seen: set[str] = set()
    for url in urls:
        if url in seen:
            continue
        seen.add(url)
        host = _host_key(url)
        queues.setdefault(host, deque()).append(url)

    scheduled: list[str] = []
    while queues and len(scheduled) < max_urls:
        for host in list(queues.keys()):
            if len(scheduled) >= max_urls:
                break
            queue = queues[host]
            scheduled.append(queue.popleft())
            if not queue:
                del queues[host]
    return scheduled


def _fetch(url: str, *, deadline: float | None = None):
    host = _host_key(url)
    remaining = (deadline - time.monotonic()) if deadline is not None else 9.0
    total_timeout = max(0.2, min(9.0, remaining))
    config = CrawlerConfig(
        content_types=CONTENT_TYPES,
        max_bytes=8_000_000,
        total_timeout=total_timeout,
        # The benchmark's own test sites can take faster requests than the open web.
        min_host_interval=0.1 if host.endswith(BENCHMARK_HOSTS) else 1.0,
    )
    return crawl_url(url, config, transport=TRANSPORT, deadline=deadline)


def index_page(page, *, deadline: float | None = None) -> tuple[Document | None, str | None]:
    """Extract, slice and store one fetched page.

    Returns (document, failure_kind) where failure_kind is None on success or
    one of 'pdf', 'xml', 'empty', 'deadline'.
    """
    remaining = (deadline - time.monotonic()) if deadline is not None else None
    if remaining is not None and remaining <= 0.1:
        log.warning("index_page skipped url=%s reason=deadline", page.final_url)
        return None, "deadline"
    if page.content_type == "application/pdf":
        pdf_timeout = min(MAX_PDF_SECONDS, remaining) if remaining is not None else MAX_PDF_SECONDS
        document = extract_pdf_document(
            page.raw_bytes, page.final_url, retrieved_at=page.retrieved_at, max_seconds=pdf_timeout
        )
        if not document.content_hash:
            return None, "pdf"
    elif page.content_type in ("application/xml", "text/xml"):
        raw = page.raw_bytes if page.raw_bytes else page.html
        document = extract_xml_document(raw, page.final_url, retrieved_at=page.retrieved_at)
        if not document.content_hash:
            return None, "xml"
    elif page.content_type in ("text/plain", "text/markdown", "application/json"):
        text = page.html.strip()
        document = Document(page.final_url, None, None, None, page.retrieved_at,
                            text, content_hash(text))
    else:
        document = extract_document(page.html, page.final_url, retrieved_at=page.retrieved_at)
    try:
        ingest_document(document, create_slices(document))
    except InvalidDocumentError:
        return None, "empty"
    return document, None


def get_or_crawl(url: str) -> Document | None:
    """The stored document, else crawl it now. Raises CrawlError."""
    cached = get_document(url)
    if cached is not None:
        return cached
    document, _ = index_page(_fetch(url))
    return document


def _search_address(search_url: str, query: str) -> str:
    for marker in ("{query}", "{q}", "%7Bquery%7D", "%7Bq%7D"):
        if marker in search_url:
            return search_url.replace(marker, urlencode({"": query})[1:])
    parts = urlsplit(search_url)
    params = parse_qsl(parts.query, keep_blank_values=True)
    name = next((key for key, value in params if not value), "q")
    params = [(key, value) for key, value in params if key != name] + [(name, query)]
    return urlunsplit(parts._replace(query=urlencode(params)))


def _crawl_batch(
    urls: list[str],
    deadline: float,
    *,
    max_concurrency: int = MAX_CONCURRENCY,
    max_host_failures: int = MAX_HOST_FAILURES,
) -> tuple[list[Document], dict[str, int]]:
    """Crawl URLs with a shared deadline, host-aware rolling pool, and failure cutoff."""
    stats = {
        "scheduled": len(urls),
        "fetched": 0,
        "indexed": 0,
        "skipped": 0,
        "pdf_failures": 0,
        "xml_failures": 0,
        "host_failures": 0,
        "deadline_hit": 0,
    }
    if not urls:
        return [], stats

    pending: deque[str] = deque(urls)
    host_failures: dict[str, int] = {}
    active: dict = {}
    documents: list[Document] = []
    workers = max(1, min(max_concurrency, len(urls)))
    pool = ThreadPoolExecutor(max_workers=workers)

    def submit_available() -> None:
        while pending and len(active) < workers:
            if time.monotonic() >= deadline - 0.1:
                stats["deadline_hit"] = 1
                stats["skipped"] += len(pending)
                pending.clear()
                return
            url = pending.popleft()
            host = _host_key(url)
            if host_failures.get(host, 0) >= max_host_failures:
                stats["skipped"] += 1
                continue
            future = pool.submit(_fetch, url, deadline=deadline)
            active[future] = (url, host)

    try:
        submit_available()
        while active:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                stats["deadline_hit"] = 1
                stats["skipped"] += len(active) + len(pending)
                pending.clear()
                for future in active:
                    future.cancel()
                break
            done, _ = wait(active.keys(), timeout=remaining, return_when=FIRST_COMPLETED)
            if not done:
                stats["deadline_hit"] = 1
                stats["skipped"] += len(active) + len(pending)
                pending.clear()
                for future in active:
                    future.cancel()
                break
            for future in done:
                url, host = active.pop(future)
                try:
                    page = future.result()
                except CrawlError as error:
                    host_failures[host] = host_failures.get(host, 0) + 1
                    stats["host_failures"] += 1
                    stats["skipped"] += 1
                    log.warning("skipped %s (host=%s fail=%d): %s",
                                url, host, host_failures[host], error)
                    continue
                except Exception as error:
                    host_failures[host] = host_failures.get(host, 0) + 1
                    stats["host_failures"] += 1
                    stats["skipped"] += 1
                    log.warning("skipped %s (host=%s unexpected=%s)",
                                url, host, type(error).__name__)
                    continue
                stats["fetched"] += 1
                document, failure_kind = index_page(page, deadline=deadline)
                if document is not None:
                    documents.append(document)
                    stats["indexed"] += 1
                else:
                    stats["skipped"] += 1
                    if failure_kind == "pdf":
                        stats["pdf_failures"] += 1
                    elif failure_kind == "xml":
                        stats["xml_failures"] += 1
                    elif failure_kind == "deadline":
                        stats["deadline_hit"] = 1
                        stats["skipped"] += len(pending) + len(active)
                        pending.clear()
                        for remaining_future in active:
                            remaining_future.cancel()
                        active.clear()
                        break
            submit_available()
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    return documents, stats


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
            page = _fetch(address, deadline=deadline)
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

    ranked = [url for url, _ in sorted(links.items(), key=overlap, reverse=True)]
    chosen = schedule_by_host(ranked, MAX_PAGES)
    crawl_started = time.monotonic()
    documents, stats = _crawl_batch(chosen, deadline)
    log.info(
        "site_crawl q=%r crawl_ms=%.0f scheduled=%d fetched=%d indexed=%d skipped=%d host_failures=%d deadline_hit=%d",
        query[:80], (time.monotonic() - crawl_started) * 1000,
        stats["scheduled"], stats["fetched"], stats["indexed"],
        stats["skipped"], stats["host_failures"], stats["deadline_hit"],
    )
    return documents


def discover_and_index(
    query: str,
    max_age_days: int | None = None,
    *,
    role: str | None = None,
    budget_seconds: float = WEB_BUDGET_SECONDS,
    max_crawl: int = MAX_WEB_CRAWL,
) -> tuple[int, int, int]:
    """Discover open-web URLs via You.com and crawl/index new ones under one deadline.

    Returns (discovered, crawled, indexed) counts. Never raises on provider or
    per-page crawl failures.
    """
    overall_started = time.monotonic()
    deadline = overall_started + max(0.5, budget_seconds)
    search_query = you_search.build_search_query(query, role)
    remaining_for_discovery = max(0.5, budget_seconds - MIN_CRAWL_RESERVE_SECONDS)
    discovery_timeout = min(MAX_DISCOVERY_TIMEOUT_SECONDS, remaining_for_discovery)

    discovery_started = time.monotonic()
    discovered = you_search.discover_urls(
        search_query,
        count=10,
        max_age_days=max_age_days,
        timeout=discovery_timeout,
    )
    discovery_ms = (time.monotonic() - discovery_started) * 1000
    if not discovered:
        return 0, 0, 0

    candidates = [item.url for item in discovered if get_document(item.url) is None]
    to_crawl = schedule_by_host(candidates, max_crawl)

    if not to_crawl or time.monotonic() >= deadline - 0.25:
        deadline_hit = 1 if to_crawl else 0
        log.info(
            "web_discovery q=%r discovery_ms=%.0f crawl_ms=0 discovered=%d scheduled=0 "
            "fetched=0 indexed=0 skipped=%d pdf_failures=0 xml_failures=0 host_failures=0 deadline_hit=%d",
            search_query[:100], discovery_ms, len(discovered), len(to_crawl), deadline_hit,
        )
        return len(discovered), 0, 0

    crawl_started = time.monotonic()
    _, stats = _crawl_batch(to_crawl, deadline)
    crawl_ms = (time.monotonic() - crawl_started) * 1000
    log.info(
        "web_discovery q=%r discovery_ms=%.0f crawl_ms=%.0f discovered=%d scheduled=%d "
        "fetched=%d indexed=%d skipped=%d pdf_failures=%d xml_failures=%d host_failures=%d deadline_hit=%d",
        search_query[:100], discovery_ms, crawl_ms, len(discovered),
        stats["scheduled"], stats["fetched"], stats["indexed"], stats["skipped"],
        stats["pdf_failures"], stats["xml_failures"], stats["host_failures"], stats["deadline_hit"],
    )
    return len(discovered), stats["fetched"], stats["indexed"]
