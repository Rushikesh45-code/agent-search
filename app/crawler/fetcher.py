"""Safe single-page fetching: SSRF protection, limits, robots.txt, rate limiting."""

import ipaddress
import socket
import threading
import time
import zlib
from datetime import datetime, timezone

import httpx
from bs4.dammit import UnicodeDammit

from app.crawler.config import CrawlerConfig
from app.crawler.errors import (
    BlockedDestinationError,
    FetchError,
    FetchTimeoutError,
    HTTPStatusError,
    InvalidURLError,
    ResponseTooLargeError,
    RobotsDisallowedError,
    UnsupportedContentError,
)
from app.crawler.models import FetchResult
from app.crawler.robots import RobotsRules, parse_robots

REDIRECT_CODES = {301, 302, 303, 307, 308}
ROBOTS_TTL = 3600
ROBOTS_MAX_BYTES = 500_000
# IPv6 ranges that embed an IPv4 address and could tunnel to an internal host.
TUNNEL_NETWORKS = (ipaddress.ip_network("64:ff9b::/96"), ipaddress.ip_network("2002::/16"))

_lock = threading.Lock()
_next_slot: dict[str, float] = {}
_robots_cache: dict[str, tuple[float, RobotsRules]] = {}


def crawl_url(
    url: str,
    config: CrawlerConfig | None = None,
    transport: httpx.BaseTransport | None = None,
    *,
    deadline: float | None = None,
) -> FetchResult:
    """Fetch one page. Raises a CrawlError subclass on any failure.

    `transport` exists for tests; leave it as None in application code.
    `deadline` is an optional monotonic timestamp to share a budget across calls.
    """
    config = config or CrawlerConfig()
    own_deadline = time.monotonic() + config.total_timeout
    effective_deadline = min(own_deadline, deadline) if deadline is not None else own_deadline
    current = _parse_url(url, config)

    for _ in range(config.max_redirects + 1):
        if time.monotonic() >= effective_deadline:
            raise FetchTimeoutError(f"Total time budget exceeded for {url}")
        delay = None
        if config.respect_robots:
            rules = _robots_for(current, config, transport, effective_deadline)
            if not rules.allows(current.raw_path.decode("ascii")):
                raise RobotsDisallowedError(f"robots.txt disallows {current}")
            delay = rules.crawl_delay
        if delay and delay > config.max_crawl_delay:
            raise RobotsDisallowedError(f"{current.host} asks for a {delay}s crawl delay")

        status, headers, body = _request(
            current, config, transport, effective_deadline, config.max_bytes,
            interval=max(config.min_host_interval, delay or 0), html_only=True,
        )
        if status in REDIRECT_CODES:
            current = _redirect_target(current, headers, config)
            continue
        if status != 200:
            raise HTTPStatusError(status, str(current))

        content_type, charset = _content_type(headers)
        is_pdf = content_type == "application/pdf"
        return FetchResult(
            url=url,
            final_url=str(current),
            status_code=status,
            content_type=content_type,
            html="" if is_pdf else _decode(body, charset),
            retrieved_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            raw_bytes=body if (is_pdf or content_type in ("application/xml", "text/xml")) else b"",
        )

    raise FetchError(f"More than {config.max_redirects} redirects for {url}")


def _parse_url(url: str, config: CrawlerConfig) -> httpx.URL:
    if not isinstance(url, str) or not url or len(url) > 2048:
        raise InvalidURLError("URL must be a non-empty string of at most 2048 characters")
    if "\\" in url or any(ord(char) <= 32 or ord(char) == 127 for char in url):
        raise InvalidURLError("URL contains whitespace, control characters or backslashes")
    try:
        parsed = httpx.URL(url)
        port = parsed.port or {"http": 80, "https": 443}.get(parsed.scheme)
    except (httpx.InvalidURL, ValueError, UnicodeError) as error:
        raise InvalidURLError(f"Malformed URL: {url}") from error
    if parsed.scheme not in ("http", "https"):
        raise InvalidURLError(f"Only http and https are allowed: {url}")
    if not parsed.host:
        raise InvalidURLError(f"URL has no host: {url}")
    if parsed.userinfo:
        raise InvalidURLError("URLs containing credentials are not allowed")
    if port not in config.allowed_ports:
        raise InvalidURLError(f"Port {port} is not allowed")
    return parsed.copy_with(fragment=None)


def _is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%")[0])
    if ip.version == 6:
        if ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        elif any(ip in network for network in TUNNEL_NETWORKS):
            return False
    return ip.is_global and not ip.is_multicast


def _resolve_public(host: str, port: int) -> list[str]:
    """Resolve once; reject the host if ANY of its addresses is non-public."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as error:
        raise FetchError(f"Could not resolve {host}") from error
    addresses = list(dict.fromkeys(info[4][0] for info in infos))
    if not addresses or not all(_is_public(address) for address in addresses):
        raise BlockedDestinationError(f"{host} is not a public destination")
    return addresses


def _wait_for_turn(host: str, interval: float, deadline: float) -> None:
    with _lock:
        now = time.monotonic()
        slot = max(now, _next_slot.get(host, 0.0))
        if slot >= deadline:
            raise FetchTimeoutError(f"Rate limit wait for {host} exceeds the time budget")
        _next_slot[host] = slot + interval
    time.sleep(max(0.0, slot - now))


def _request(url, config, transport, deadline, max_bytes, interval, html_only):
    """One request, no redirects. Returns (status, headers, body)."""
    host = url.raw_host.decode("ascii")
    addresses = _resolve_public(host, url.port or (443 if url.scheme == "https" else 80))
    # Reserve rate-limit slot before issuing the request so failed or timed-out
    # attempts do not trigger rapid bursts against the same host.
    _wait_for_turn(host, interval, deadline)
    headers = {
        "Host": url.netloc.decode("ascii"),
        "User-Agent": config.user_agent,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,text/xml;q=0.9,application/pdf;q=0.8,*/*;q=0.5",
        "Accept-Encoding": "identity",
    }
    last_error: Exception | None = None

    for address in addresses:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise FetchTimeoutError(f"Total time budget exceeded for {url}")
        call_timeout = httpx.Timeout(
            min(config.read_timeout, remaining),
            connect=min(config.connect_timeout, remaining),
        )
        try:
            # Connect to the address we just validated, so a second DNS lookup
            # cannot swap in a private one. TLS still verifies the real host.
            # trust_env=False: an env proxy would do its own DNS lookup.
            with httpx.Client(transport=transport, timeout=call_timeout, trust_env=False) as client:
                with client.stream(
                    "GET",
                    url.copy_with(host=address),
                    headers=headers,
                    extensions={"sni_hostname": host},
                ) as response:
                    body = b""
                    if response.status_code == 200:
                        if html_only:
                            content_type, _ = _content_type(response.headers)
                            if content_type not in config.content_types:
                                raise UnsupportedContentError(
                                    f"Unsupported content type: {content_type or 'missing'}"
                                )
                        body = _read_body(response, max_bytes, deadline)
                    return response.status_code, response.headers, body
        except (httpx.ConnectError, httpx.ConnectTimeout) as error:
            last_error = error  # try the next validated address
        except httpx.TimeoutException as error:
            raise FetchTimeoutError(f"Timed out fetching {url}") from error
        except httpx.HTTPError as error:
            raise FetchError(f"Request failed for {url}: {error}") from error

    if isinstance(last_error, httpx.TimeoutException):
        raise FetchTimeoutError(f"Timed out connecting to {url}") from last_error
    raise FetchError(f"Could not connect to {url}: {last_error}") from last_error


def _read_body(response: httpx.Response, max_bytes: int, deadline: float) -> bytes:
    """Read the body, capping the DECOMPRESSED size so zip bombs cannot expand."""
    declared = response.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > max_bytes:
        raise ResponseTooLargeError(f"Response declares {declared} bytes")

    encoding = response.headers.get("content-encoding", "identity").strip().lower()
    if encoding in ("", "identity"):
        decompressor = None
    elif encoding in ("gzip", "deflate"):
        decompressor = zlib.decompressobj(zlib.MAX_WBITS | 32)  # gzip or zlib header
    else:
        raise UnsupportedContentError(f"Unsupported content encoding: {encoding}")

    body = bytearray()
    for chunk in response.iter_raw():
        if time.monotonic() >= deadline:
            raise FetchTimeoutError("Total time budget exceeded while downloading")
        if decompressor:
            try:
                chunk = decompressor.decompress(chunk, max_bytes + 1 - len(body))
            except zlib.error as error:
                raise FetchError("Corrupt compressed response") from error
        body += chunk
        if len(body) > max_bytes:
            raise ResponseTooLargeError(f"Response is larger than {max_bytes} bytes")
    return bytes(body)


def _redirect_target(current: httpx.URL, headers, config) -> httpx.URL:
    location = headers.get("location")
    if not location:
        raise FetchError(f"Redirect without a Location header from {current}")
    try:
        target = str(current.join(location))
    except (httpx.InvalidURL, ValueError, UnicodeError) as error:
        raise InvalidURLError(f"Malformed redirect from {current}") from error
    return _parse_url(target, config)  # the address is re-checked before the request


def _content_type(headers) -> tuple[str, str | None]:
    value = headers.get("content-type", "")
    mime, *parameters = value.split(";")
    charset = None
    for parameter in parameters:
        name, _, setting = parameter.strip().partition("=")
        if name.lower() == "charset":
            charset = setting.strip("\"' ") or None
    return mime.strip().lower(), charset


def _decode(body: bytes, charset: str | None) -> str:
    if not body:
        return ""
    known = [charset] if charset else []
    decoded = UnicodeDammit(body, known_definite_encodings=known, is_html=True).unicode_markup
    return decoded if decoded is not None else body.decode("utf-8", errors="replace")


def _robots_for(url: httpx.URL, config, transport, deadline) -> RobotsRules:
    """Fetch and cache robots.txt. Unreachable or 401/403 means do not crawl."""
    origin = f"{url.scheme}://{url.netloc.decode('ascii')}"
    cached = _robots_cache.get(origin)
    if cached and cached[0] > time.monotonic():
        return cached[1]

    current = _parse_url(f"{origin}/robots.txt", config)
    for _ in range(config.max_redirects + 1):
        try:
            status, headers, body = _request(
                current, config, transport, deadline, ROBOTS_MAX_BYTES,
                interval=config.min_host_interval, html_only=False,
            )
        except ResponseTooLargeError as error:
            raise RobotsDisallowedError(f"robots.txt for {origin} is too large") from error
        if status not in REDIRECT_CODES:
            break
        current = _redirect_target(current, headers, config)
    else:
        raise RobotsDisallowedError(f"Too many redirects for {origin}/robots.txt")

    if status == 200:
        rules = parse_robots(body.decode("utf-8-sig", errors="replace"), config.robots_agent)
    elif 400 <= status < 500 and status not in (401, 403, 429):
        rules = RobotsRules()  # no robots.txt: everything is allowed
    else:
        raise RobotsDisallowedError(f"robots.txt for {origin} returned HTTP {status}")

    _robots_cache[origin] = (time.monotonic() + ROBOTS_TTL, rules)
    return rules


def reset_state() -> None:
    """Clear the robots.txt cache and rate-limit slots (used by tests)."""
    with _lock:
        _next_slot.clear()
        _robots_cache.clear()
