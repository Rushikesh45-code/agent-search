import gzip
import socket

import httpx
import pytest

from app import crawler
from app.crawler import fetcher
from app.crawler.robots import parse_robots

PUBLIC_IP = "93.184.215.14"
HOSTS = {"example.com": [PUBLIC_IP], "other.example": [PUBLIC_IP]}
CONFIG = crawler.CrawlerConfig(min_host_interval=0)


@pytest.fixture(autouse=True)
def fake_dns(monkeypatch):
    """No real DNS. Unknown names resolve to themselves (works for IP literals)."""

    def getaddrinfo(host, port, *args, **kwargs):
        addresses = HOSTS.get(host) or {"localhost": ["127.0.0.1"]}.get(host) or [host]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, port)) for a in addresses]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    fetcher.reset_state()


def serve(page, robots=None):
    """Mock transport: `robots` answers /robots.txt, `page` answers the rest."""
    seen = []

    def handler(request):
        seen.append(request)
        if request.url.path == "/robots.txt":
            return robots or httpx.Response(404)
        return page(request) if callable(page) else page

    return httpx.MockTransport(handler), seen


def html(body="<p>hi</p>", **headers):
    return httpx.Response(
        200, headers={"content-type": "text/html; charset=utf-8", **headers},
        stream=httpx.ByteStream(body if isinstance(body, bytes) else body.encode()),
    )


def fetch(transport, url="https://example.com/page", config=CONFIG):
    return crawler.crawl_url(url, config, transport=transport)


def test_valid_url_is_fetched_from_the_validated_address():
    transport, seen = serve(html("<p>café</p>"))
    result = fetch(transport)
    assert result.status_code == 200
    assert result.final_url == "https://example.com/page"
    assert "café" in result.html
    request = seen[-1]
    assert request.url.host == PUBLIC_IP
    assert request.headers["host"] == "example.com"
    assert request.extensions["sni_hostname"] == "example.com"
    assert request.headers["user-agent"].startswith("AgentSearchBot")


@pytest.mark.parametrize("url", [
    "", "not a url", "https://", "example.com/page", "https://user:pw@example.com/",
    "https://example.com\\@127.0.0.1/", "https://example.com:22/",
    "https://example.com:99999/",
])
def test_invalid_url(url):
    with pytest.raises(crawler.InvalidURLError):
        fetch(serve(html())[0], url)


@pytest.mark.parametrize("url", ["ftp://example.com/a", "file:///etc/passwd", "gopher://example.com/"])
def test_unsupported_protocol(url):
    with pytest.raises(crawler.InvalidURLError):
        fetch(serve(html())[0], url)


@pytest.mark.parametrize("url", [
    "http://localhost/", "http://127.0.0.1/", "http://10.0.0.5/", "http://192.168.1.1/",
    "http://172.16.0.1/", "http://169.254.169.254/latest/meta-data/", "http://0.0.0.0/",
    "http://100.64.0.1/", "http://[::1]/", "http://[fc00::1]/", "http://[fe80::1]/",
    "http://[::ffff:127.0.0.1]/", "http://[64:ff9b::a00:1]/",
])
def test_private_destinations_are_blocked_without_any_request(url):
    transport, seen = serve(html())
    with pytest.raises(crawler.BlockedDestinationError):
        fetch(transport, url)
    assert seen == []


def test_host_with_one_private_address_is_blocked(monkeypatch):
    monkeypatch.setitem(HOSTS, "mixed.example", [PUBLIC_IP, "10.0.0.1"])
    with pytest.raises(crawler.BlockedDestinationError):
        fetch(serve(html())[0], "https://mixed.example/")


def test_redirect_is_followed_and_relative_locations_resolved():
    def page(request):
        if request.url.path == "/page":
            return httpx.Response(302, headers={"location": "/new"})
        return html()

    assert fetch(serve(page)[0]).final_url == "https://example.com/new"


def test_redirect_to_private_address_is_blocked():
    transport, seen = serve(httpx.Response(302, headers={"location": "http://127.0.0.1/admin"}))
    with pytest.raises(crawler.BlockedDestinationError):
        fetch(transport)
    assert all(request.url.host == PUBLIC_IP for request in seen)


def test_redirect_loop_stops():
    transport, _ = serve(httpx.Response(302, headers={"location": "/page"}))
    with pytest.raises(crawler.FetchError, match="redirects"):
        fetch(transport)


@pytest.mark.parametrize("status", [204, 404, 429, 500])
def test_http_error_status(status):
    with pytest.raises(crawler.HTTPStatusError) as error:
        fetch(serve(httpx.Response(status))[0])
    assert error.value.status_code == status


@pytest.mark.parametrize("raised, expected", [
    (httpx.ReadTimeout, crawler.FetchTimeoutError),
    (httpx.ConnectTimeout, crawler.FetchTimeoutError),
    (httpx.ConnectError, crawler.FetchError),
])
def test_network_failures(raised, expected):
    def page(request):
        raise raised("boom", request=request)

    with pytest.raises(expected):
        fetch(serve(page)[0])


SMALL = crawler.CrawlerConfig(min_host_interval=0, max_bytes=1000)


@pytest.mark.parametrize("response", [
    html("x" * 2000),
    html("x", **{"content-length": "999999"}),
    html(gzip.compress(b"x" * 1_000_000), **{"content-encoding": "gzip"}),
])
def test_oversized_response(response):
    with pytest.raises(crawler.ResponseTooLargeError):
        fetch(serve(response)[0], config=SMALL)


def test_small_gzip_response_is_decompressed():
    response = html(gzip.compress(b"<p>zipped</p>"), **{"content-encoding": "gzip"})
    assert fetch(serve(response)[0]).html == "<p>zipped</p>"


@pytest.mark.parametrize("headers", [{"content-type": "application/pdf"}, {}])
def test_unsupported_content_type(headers):
    with pytest.raises(crawler.UnsupportedContentError):
        fetch(serve(httpx.Response(200, headers=headers, stream=httpx.ByteStream(b"x")))[0])


def test_robots_disallow():
    robots = html("User-agent: *\nDisallow: /pa*")
    transport, seen = serve(html(), robots)
    with pytest.raises(crawler.RobotsDisallowedError):
        fetch(transport)
    assert [request.url.path for request in seen] == ["/robots.txt"]


@pytest.mark.parametrize("status", [401, 403, 429, 503])
def test_unavailable_robots_means_no_crawl(status):
    with pytest.raises(crawler.RobotsDisallowedError):
        fetch(serve(html(), httpx.Response(status))[0])


def test_long_crawl_delay_is_refused():
    robots = html("User-agent: *\nCrawl-delay: 120")
    with pytest.raises(crawler.RobotsDisallowedError, match="crawl delay"):
        fetch(serve(html(), robots)[0])


def test_requests_to_one_host_are_spaced(monkeypatch):
    sleeps = []
    monkeypatch.setattr(fetcher.time, "sleep", sleeps.append)
    fetch(serve(html())[0], config=crawler.CrawlerConfig(min_host_interval=1))
    assert max(sleeps) > 0.5


@pytest.mark.parametrize("rules, path, allowed", [
    ("Disallow: /private", "/private/a", False),
    ("Disallow: /private\nAllow: /private/ok", "/private/ok", True),
    ("Disallow: /*.pdf$", "/a/b.pdf", False),
    ("Disallow: /*.pdf$", "/a/b.pdf?x=1", True),
    ("Disallow: /a*/c", "/abb/c/d", False),
    ("Disallow:", "/anything", True),
])
def test_robots_matching(rules, path, allowed):
    assert parse_robots(f"User-agent: *\n{rules}", "AgentSearchBot").allows(path) is allowed


def test_robots_specific_group_beats_wildcard():
    text = "User-agent: *\nDisallow: /\n\nUser-agent: AgentSearchBot\nDisallow: /x"
    rules = parse_robots(text, "AgentSearchBot")
    assert rules.allows("/page") and not rules.allows("/x")
