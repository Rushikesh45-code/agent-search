import json
import logging
import socket

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api import discover
from app.crawler import fetcher
from app.database import get_document, ingest_document
from app.main import app
from app.search.providers import you_search
from tests.helpers import page as seed_page

FAKE_KEY = "ydc-secret-test-key-12345"


@pytest.fixture(autouse=True)
def reset_you_cache():
    you_search.clear_cache()
    yield
    you_search.clear_cache()


def test_discover_urls_success_and_request_shape(monkeypatch):
    seen = {}

    def handler(request: httpx.Request):
        seen["method"] = request.method
        seen["url"] = str(request.url)
        seen["api_key"] = request.headers.get("X-API-Key")
        seen["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(200, json={
            "results": {
                "web": [
                    {
                        "url": "https://example.org/docs/guide#intro",
                        "title": "Guide",
                        "description": "Official guide",
                        "page_age": "2026-10-01T00:00:00",
                        "contents": {"highlights": ["Key passage"]},
                    },
                    {
                        "url": "https://example.org/docs/guide",
                        "title": "Duplicate",
                        "description": "Should be deduplicated",
                    },
                ]
            }
        })

    monkeypatch.setenv("YDC_API_KEY", FAKE_KEY)
    results = you_search.discover_urls(
        "Python documentation",
        count=10,
        max_age_days=30,
        transport=httpx.MockTransport(handler),
    )
    assert seen["method"] == "POST"
    assert seen["url"] == "https://ydc-index.io/v1/search"
    assert seen["api_key"] == FAKE_KEY
    assert seen["body"]["query"] == "Python documentation"
    assert seen["body"]["count"] == 10
    assert seen["body"]["freshness"] == "month"
    assert seen["body"]["extraction"] == {"extraction_mode": "highlights"}
    assert len(results) == 1
    assert results[0].url == "https://example.org/docs/guide"
    assert results[0].title == "Guide"
    assert results[0].highlights == ("Key passage",)


def test_discover_urls_caches_identical_queries(monkeypatch):
    calls = 0

    def handler(request: httpx.Request):
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"results": {"web": [{"url": "https://example.org/a", "title": "A"}]}})

    monkeypatch.setenv("YDC_API_KEY", FAKE_KEY)
    transport = httpx.MockTransport(handler)
    first = you_search.discover_urls("cached query", transport=transport)
    second = you_search.discover_urls("cached query", transport=transport)
    assert calls == 1
    assert first == second


def test_discover_urls_empty_and_missing_key(monkeypatch):
    monkeypatch.delenv("YDC_API_KEY", raising=False)
    called = False

    def handler(request: httpx.Request):
        nonlocal called
        called = True
        return httpx.Response(200, json={"results": {"web": []}})

    assert you_search.discover_urls("anything", transport=httpx.MockTransport(handler)) == []
    assert not called

    monkeypatch.setenv("YDC_API_KEY", FAKE_KEY)
    assert you_search.discover_urls("empty", transport=httpx.MockTransport(handler)) == []
    assert called


@pytest.mark.parametrize("response", [
    httpx.Response(401, json={"error": "invalid api key"}),
    httpx.Response(403, json={"error": "forbidden"}),
    httpx.Response(429, json={"error": "rate limited"}),
    httpx.Response(503, text="service unavailable"),
    httpx.Response(200, text="{not valid json"),
    httpx.Response(200, json={"unexpected": []}),
])
def test_discover_urls_error_responses_never_crash_or_leak_key(monkeypatch, caplog, response):
    monkeypatch.setenv("YDC_API_KEY", FAKE_KEY)
    caplog.set_level(logging.INFO)
    result = you_search.discover_urls(
        "test query",
        transport=httpx.MockTransport(lambda req: response),
    )
    assert result == []
    assert FAKE_KEY not in caplog.text


def test_discover_urls_timeout_never_crashes_or_leaks_key(monkeypatch, caplog):
    def handler(request: httpx.Request):
        raise httpx.ReadTimeout("timed out", request=request)

    monkeypatch.setenv("YDC_API_KEY", FAKE_KEY)
    caplog.set_level(logging.INFO)
    assert you_search.discover_urls("slow query", transport=httpx.MockTransport(handler)) == []
    assert FAKE_KEY not in caplog.text


def test_discover_urls_filters_unsafe_and_duplicate_urls(monkeypatch):
    bad_urls = [
        "ftp://example.org/file",
        "file:///etc/passwd",
        "http://127.0.0.1/secret",
        "http://localhost:8000/",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/admin",
        "https://user:pass@example.org/",
        "https://example.org\\@evil.com/",
        "https://safe.example.org/page",
        "https://safe.example.org/page#section-2",
    ]
    payload = {"results": {"web": [{"url": u, "title": "t"} for u in bad_urls]}}
    monkeypatch.setenv("YDC_API_KEY", FAKE_KEY)
    results = you_search.discover_urls(
        "safety",
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=payload)),
    )
    assert [r.url for r in results] == ["https://safe.example.org/page"]


def test_build_search_query_preserves_exact_and_long_queries():
    legal = 'Brown v. Board of Education, 347 U.S. 483 (1954) majority opinion'
    assert you_search.build_search_query(legal, "legal researcher") == legal
    assert you_search.build_search_query("Boeing FY2018 10-K total assets", "finance") == "Boeing FY2018 10-K total assets"
    assert you_search.build_search_query("Cloudflare Workers paid plan", "finance") == "Cloudflare Workers paid plan finance"


def test_find_with_source_null_discovers_crawls_and_indexes_locally(monkeypatch, tmp_path, caplog):
    you_calls = 0

    def you_handler(request: httpx.Request):
        nonlocal you_calls
        you_calls += 1
        return httpx.Response(200, json={
            "results": {
                "web": [
                    {"url": "https://sec-example.org/boeing-2018", "title": "Boeing 2018 10-K"},
                ]
            }
        })

    def web_handler(request: httpx.Request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        host = request.headers.get("host", "")
        if host == "site.example.org" and request.url.path == "/search":
            return httpx.Response(200, headers={"content-type": "text/html"},
                                  stream=httpx.ByteStream(b'<a href="/local-item">local</a>'))
        if host == "site.example.org" and request.url.path == "/local-item":
            html = "<html><head><title>Local Site Item</title></head><body><p>Specific site result.</p></body></html>"
            return httpx.Response(200, headers={"content-type": "text/html"},
                                  stream=httpx.ByteStream(html.encode()))
        html = (
            '<html><head><title>Boeing 2018 10-K</title>'
            '<meta property="article:published_time" content="2019-02-08"></head>'
            '<body><article><h1>Consolidated Statements</h1>'
            '<p>Property, plant and equipment, net: 12,645 million.</p></article></body></html>'
        )
        return httpx.Response(200, headers={"content-type": "text/html"},
                              stream=httpx.ByteStream(html.encode()))

    monkeypatch.setenv("AGENTSEARCH_DB", str(tmp_path / "you.db"))
    monkeypatch.setenv("YDC_API_KEY", FAKE_KEY)
    monkeypatch.setattr(socket, "getaddrinfo",
                        lambda h, p, *a, **k: [(2, 1, 6, "", ("93.184.215.14", p))])
    monkeypatch.setattr(you_search, "TRANSPORT", httpx.MockTransport(you_handler))
    monkeypatch.setattr(discover, "TRANSPORT", httpx.MockTransport(web_handler))
    fetcher.reset_state()
    caplog.set_level(logging.INFO)

    with TestClient(app) as client:
        res = client.post("/find", json={
            "contract": "agent-search/1",
            "query": "Boeing 2018 10-K property plant equipment",
            "role": None,
            "freshness": None,
        })
        assert res.status_code == 200
        results = res.json()["results"]
        assert you_calls == 1
        assert results[0]["url"] == "https://sec-example.org/boeing-2018"
        assert results[0]["date"] == "2019-02-08"
        assert get_document("https://sec-example.org/boeing-2018") is not None

        outline = client.post("/inspect", json={
            "url": results[0]["url"],
            "query": "property plant equipment",
        }).json()["outline"]
        assert outline
        opened = client.post("/open", json={
            "url": results[0]["url"],
            "slice_id": outline[0]["slice_id"],
        }).json()
        assert "12,645" in opened["content"]

        # source.search_url MUST stay site-specific and NOT call You.com.
        site_res = client.post("/find", json={
            "contract": "agent-search/1",
            "query": "specific site result",
            "role": None,
            "freshness": None,
            "source": {"search_url": "https://site.example.org/search"},
        })
        assert site_res.status_code == 200
        assert you_calls == 1
        assert site_res.json()["results"][0]["url"] == "https://site.example.org/local-item"

    assert FAKE_KEY not in caplog.text


def test_find_falls_back_to_local_only_without_api_key(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTSEARCH_DB", str(tmp_path / "local.db"))
    monkeypatch.delenv("YDC_API_KEY", raising=False)

    with TestClient(app) as client:
        ingest_document(*seed_page(
            "https://docs.example.org/python",
            "Python virtual environments keep dependencies isolated.",
            title="Python venv",
        ))
        res = client.post("/find", json={"query": "Python virtual environments"})
        assert res.status_code == 200
        assert res.json()["results"][0]["url"] == "https://docs.example.org/python"


def test_discover_urls_rejects_oversized_response(monkeypatch):
    oversized = b"x" * (you_search.MAX_RESPONSE_BYTES + 10)
    monkeypatch.setenv("YDC_API_KEY", FAKE_KEY)
    results = you_search.discover_urls(
        "huge response",
        transport=httpx.MockTransport(
            lambda req: httpx.Response(200, stream=httpx.ByteStream(oversized))
        ),
    )
    assert results == []
