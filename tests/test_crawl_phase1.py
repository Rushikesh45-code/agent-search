import logging
import socket
import time

import httpx
import pymupdf
import pytest
from fastapi.testclient import TestClient

from app.api import discover
from app.crawler import CrawlerConfig, fetcher
from app.crawler.config import DEFAULT_USER_AGENT
from app.crawler.pdf_extractor import TRUNCATION_MARKER, extract_pdf_document
from app.crawler.xml_extractor import extract_xml_document
from app.database import get_document, ingest_document
from app.main import app
from app.search.providers import you_search
from tests.helpers import page as seed_page


def _make_pdf(pages: list[str], *, title: str = "", encrypt: bool = False) -> bytes:
    doc = pymupdf.open()
    if title:
        doc.set_metadata({"title": title})
    for text in pages:
        page = doc.new_page()
        page.insert_text((72, 72), text)
    if encrypt:
        data = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="secret")
    else:
        data = doc.tobytes()
    doc.close()
    return data


@pytest.fixture(autouse=True)
def reset_state():
    you_search.clear_cache()
    fetcher.reset_state()
    yield
    you_search.clear_cache()
    fetcher.reset_state()


# --- Host-aware scheduling ---


def test_schedule_by_host_interleaves_deduplicates_and_bounds():
    urls = [
        "https://a.example/1",
        "https://a.example/2",
        "https://a.example/3",
        "https://a.example/1",  # duplicate
        "https://b.example/1",
        "https://b.example/2",
        "https://c.example/1",
    ]
    scheduled = discover.schedule_by_host(urls, max_urls=5)
    assert scheduled == [
        "https://a.example/1",
        "https://b.example/1",
        "https://c.example/1",
        "https://a.example/2",
        "https://b.example/2",
    ]


def test_crawl_batch_cuts_off_failing_host_and_continues_others(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTSEARCH_DB", str(tmp_path / "cutoff.db"))
    from app.database import initialize_database
    initialize_database()
    requested: list[str] = []

    def handler(request: httpx.Request):
        host = request.headers.get("host", "")
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        requested.append(f"{host}{request.url.path}")
        if host == "bad.example":
            return httpx.Response(500)
        html = f"<html><head><title>OK {request.url.path}</title></head><body><p>Good content.</p></body></html>"
        return httpx.Response(200, headers={"content-type": "text/html"},
                              stream=httpx.ByteStream(html.encode()))

    monkeypatch.setattr(socket, "getaddrinfo",
                        lambda h, p, *a, **k: [(2, 1, 6, "", ("93.184.215.14", p))])
    monkeypatch.setattr(discover, "TRANSPORT", httpx.MockTransport(handler))

    urls = [
        "https://bad.example/1",
        "https://bad.example/2",
        "https://bad.example/3",
        "https://bad.example/4",
        "https://good.example/1",
    ]
    ordered = discover.schedule_by_host(urls, max_urls=10)
    assert ordered[0] == "https://bad.example/1"
    assert ordered[1] == "https://good.example/1"

    docs, stats = discover._crawl_batch(
        ordered, deadline=time.monotonic() + 8.0, max_concurrency=1, max_host_failures=2
    )
    assert [d.url for d in docs] == ["https://good.example/1"]
    assert "bad.example/1" in requested and "bad.example/2" in requested
    assert "bad.example/3" not in requested and "bad.example/4" not in requested
    assert stats["host_failures"] == 2
    assert stats["skipped"] == 4


def test_crawl_batch_skips_host_after_repeated_failures(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTSEARCH_DB", str(tmp_path / "batch.db"))
    from app.database import initialize_database
    initialize_database()
    calls: dict[str, int] = {}

    def handler(request: httpx.Request):
        host = request.headers.get("host", "")
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        calls[host] = calls.get(host, 0) + 1
        if host == "bad.example":
            return httpx.Response(403)
        html = "<html><head><title>Good</title></head><body><p>Healthy host page.</p></body></html>"
        return httpx.Response(200, headers={"content-type": "text/html"},
                              stream=httpx.ByteStream(html.encode()))

    monkeypatch.setattr(socket, "getaddrinfo",
                        lambda h, p, *a, **k: [(2, 1, 6, "", ("93.184.215.14", p))])
    monkeypatch.setattr(discover, "TRANSPORT", httpx.MockTransport(handler))

    docs, stats = discover._crawl_batch(
        ["https://bad.example/1", "https://bad.example/2", "https://bad.example/3",
         "https://good.example/1"],
        deadline=time.monotonic() + 8.0,
        max_concurrency=1,
        max_host_failures=2,
    )
    assert calls.get("bad.example") == 2
    assert calls.get("good.example") == 1
    assert len(docs) == 1 and docs[0].url == "https://good.example/1"
    assert stats["host_failures"] == 2
    assert stats["skipped"] == 3


# --- Deadline tests ---


def test_discover_and_index_respects_shared_deadline_and_local_fallback(monkeypatch, tmp_path, caplog):
    monkeypatch.setenv("AGENTSEARCH_DB", str(tmp_path / "dl.db"))
    monkeypatch.setenv("YDC_API_KEY", "test-secret-never-log")
    caplog.set_level(logging.INFO)

    def slow_you(request: httpx.Request):
        time.sleep(0.6)
        return httpx.Response(200, json={
            "results": {"web": [{"url": "https://slow.example/page", "title": "Slow"}]}
        })

    def slow_web(request: httpx.Request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        time.sleep(1.5)
        return httpx.Response(200, headers={"content-type": "text/html"},
                              stream=httpx.ByteStream(b"<html><body><p>late</p></body></html>"))

    monkeypatch.setattr(socket, "getaddrinfo",
                        lambda h, p, *a, **k: [(2, 1, 6, "", ("93.184.215.14", p))])
    monkeypatch.setattr(you_search, "TRANSPORT", httpx.MockTransport(slow_you))
    monkeypatch.setattr(discover, "TRANSPORT", httpx.MockTransport(slow_web))

    with TestClient(app) as client:
        ingest_document(*seed_page(
            "https://local.example/doc",
            "Cached answer for deadline query.",
            title="Local Cached",
        ))
        started = time.monotonic()
        discovered, fetched, indexed = discover.discover_and_index(
            "deadline query", budget_seconds=1.0
        )
        elapsed = time.monotonic() - started
        assert elapsed < 3.5
        assert discovered == 1
        assert indexed == 0
        # Local cached document is still returned by /find.
        res = client.post("/find", json={"query": "deadline query"})
        assert res.status_code == 200
        assert res.json()["results"][0]["url"] == "https://local.example/doc"
        assert "test-secret-never-log" not in caplog.text


# --- PDF extraction ---


def test_pdf_extraction_valid_pages_and_limits():
    pdf = _make_pdf(["Page one alpha", "Page two beta", "Page three gamma"], title="Report")
    doc = extract_pdf_document(pdf, "https://example.org/report.pdf")
    assert doc.title == "Report"
    assert doc.content_hash is not None
    assert "## Page 1" in doc.content and "Page one alpha" in doc.content
    assert "## Page 3" in doc.content and "Page three gamma" in doc.content
    assert TRUNCATION_MARKER.strip() not in doc.content

    limited = extract_pdf_document(pdf, "https://example.org/report.pdf", max_pages=2)
    assert "## Page 1" in limited.content and "## Page 2" in limited.content
    assert "Page three gamma" not in limited.content
    assert TRUNCATION_MARKER.strip() in limited.content


def test_pdf_extraction_empty_malformed_oversized_and_encrypted():
    assert extract_pdf_document(b"", "https://example.org/empty.pdf").content_hash is None
    assert extract_pdf_document(b"not a pdf", "https://example.org/bad.pdf").content_hash is None
    valid = _make_pdf(["Hello"])
    assert extract_pdf_document(valid, "https://example.org/big.pdf", max_bytes=10).content_hash is None
    encrypted = _make_pdf(["Secret"], encrypt=True)
    assert extract_pdf_document(encrypted, "https://example.org/enc.pdf").content_hash is None


# --- XML extraction & XXE security ---


def test_xml_extraction_valid_malformed_oversized_and_xxe():
    xml = (
        '<rfc><title>HTTP Semantics</title>'
        '<section><name>Caching</name><t>Freshness lifetime controls reuse.</t></section>'
        '</rfc>'
    )
    doc = extract_xml_document(xml, "https://example.org/rfc9110.xml")
    assert doc.title == "HTTP Semantics"
    assert doc.content_hash is not None
    assert "Caching" in doc.content
    assert "Freshness lifetime controls reuse." in doc.content

    assert extract_xml_document("<unclosed>", "https://example.org/bad.xml").content_hash is None
    assert extract_xml_document("", "https://example.org/empty.xml").content_hash is None
    assert extract_xml_document(xml, "https://example.org/big.xml", max_bytes=10).content_hash is None

    xxe = (
        '<?xml version="1.0"?>'
        '<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
        '<doc><title>Attack</title><t>&xxe;</t></doc>'
    )
    assert extract_xml_document(xxe, "https://example.org/xxe.xml").content_hash is None

    billion_laughs = (
        '<?xml version="1.0"?>'
        '<!DOCTYPE lolz [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;">]>'
        '<doc><t>&lol2;</t></doc>'
    )
    assert extract_xml_document(billion_laughs, "https://example.org/bomb.xml").content_hash is None


# --- End-to-end PDF/XML discovery + /inspect partial warning ---


def test_find_inspect_open_discovers_pdf_and_xml(monkeypatch, tmp_path):
    pdf_bytes = _make_pdf(["ACL 2026 accepted 950 papers.", "Appendix p2", "Appendix p3"], title="ACL Front")
    xml_bytes = (
        b'<rfc><title>RFC Example</title>'
        b'<section><name>Limits</name><t>Frame size limit is 16384 octets.</t></section></rfc>'
    )

    def you_handler(request: httpx.Request):
        return httpx.Response(200, json={
            "results": {
                "web": [
                    {"url": "https://papers.example.org/acl.pdf", "title": "ACL PDF"},
                    {"url": "https://specs.example.org/rfc.xml", "title": "RFC XML"},
                ]
            }
        })

    def web_handler(request: httpx.Request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path.endswith(".pdf"):
            return httpx.Response(200, headers={"content-type": "application/pdf"},
                                  stream=httpx.ByteStream(pdf_bytes))
        return httpx.Response(200, headers={"content-type": "application/xml"},
                              stream=httpx.ByteStream(xml_bytes))

    monkeypatch.setenv("AGENTSEARCH_DB", str(tmp_path / "media.db"))
    monkeypatch.setenv("YDC_API_KEY", "test-key")
    monkeypatch.setattr(socket, "getaddrinfo",
                        lambda h, p, *a, **k: [(2, 1, 6, "", ("93.184.215.14", p))])
    monkeypatch.setattr(you_search, "TRANSPORT", httpx.MockTransport(you_handler))
    monkeypatch.setattr(discover, "TRANSPORT", httpx.MockTransport(web_handler))

    with TestClient(app) as client:
        res_pdf = client.post("/find", json={"query": "ACL 2026 accepted papers"})
        assert res_pdf.status_code == 200
        assert any(r["url"] == "https://papers.example.org/acl.pdf" for r in res_pdf.json()["results"])
        assert get_document("https://specs.example.org/rfc.xml") is not None

        res_xml = client.post("/find", json={"query": "frame size limit 16384 octets"})
        assert any(r["url"] == "https://specs.example.org/rfc.xml" for r in res_xml.json()["results"])

        inspect_pdf = client.post("/inspect", json={"url": "https://papers.example.org/acl.pdf", "query": "papers"}).json()
        assert inspect_pdf["outline"]
        opened_pdf = client.post("/open", json={
            "url": "https://papers.example.org/acl.pdf",
            "slice_id": inspect_pdf["outline"][0]["slice_id"],
        }).json()
        assert "950" in opened_pdf["content"]


def test_user_agent_env_configuration(monkeypatch):
    monkeypatch.delenv("AGENTSEARCH_USER_AGENT", raising=False)
    assert CrawlerConfig().user_agent == DEFAULT_USER_AGENT
    assert CrawlerConfig().robots_agent == "AgentSearchBot"
    assert "@" not in DEFAULT_USER_AGENT

    monkeypatch.setenv("AGENTSEARCH_USER_AGENT", "AgentSearch contact@example.org\r\nX-Injected: bad")
    cfg = CrawlerConfig()
    assert "\r" not in cfg.user_agent and "\n" not in cfg.user_agent
    assert cfg.user_agent == "AgentSearch contact@example.org X-Injected: bad"
    assert cfg.robots_agent == "AgentSearch"


def test_xml_deep_nesting_utf16_xxe_and_literal_doctype():
    # Deeply nested XML must never raise RecursionError.
    deep = "<a>" * 1500 + "leaf" + "</a>" * 1500
    doc_deep = extract_xml_document(deep, "https://example.org/deep.xml", max_depth=32)
    assert doc_deep.content_hash is None or "leaf" not in doc_deep.content

    # UTF-16 XXE payload must be rejected even though ASCII regex would miss it.
    utf16_xxe = (
        '<?xml version="1.0" encoding="UTF-16"?>'
        '<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
        '<doc><title>Attack</title><t>&xxe;</t></doc>'
    ).encode("utf-16")
    assert extract_xml_document(utf16_xxe, "https://example.org/utf16_xxe.xml").content_hash is None

    # Legitimate XML text/CDATA mentioning "<!DOCTYPE html>" must not be rejected.
    doc_mention = (
        '<doc><title>HTML Guide</title>'
        '<t><![CDATA[Start every page with <!DOCTYPE html> for standards mode.]]></t></doc>'
    )
    parsed = extract_xml_document(doc_mention, "https://example.org/html-guide.xml")
    assert parsed.content_hash is not None
    assert "DOCTYPE html" in parsed.content


def test_crawl_url_clamps_http_timeout_to_deadline(monkeypatch):
    seen_timeouts: list[httpx.Timeout] = []
    real_client = httpx.Client

    class RecordingClient(real_client):
        def __init__(self, *args, **kwargs):
            if "timeout" in kwargs and isinstance(kwargs["timeout"], httpx.Timeout):
                seen_timeouts.append(kwargs["timeout"])
            super().__init__(*args, **kwargs)

    def handler(request: httpx.Request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, headers={"content-type": "text/html"},
                              stream=httpx.ByteStream(b"<html><body><p>ok</p></body></html>"))

    monkeypatch.setattr(socket, "getaddrinfo",
                        lambda h, p, *a, **k: [(2, 1, 6, "", ("93.184.215.14", p))])
    monkeypatch.setattr(fetcher.httpx, "Client", RecordingClient)

    deadline = time.monotonic() + 0.6
    cfg = CrawlerConfig(connect_timeout=5.0, read_timeout=10.0, total_timeout=30.0, min_host_interval=0.0)
    result = fetcher.crawl_url("https://clamp.example/page", cfg, httpx.MockTransport(handler), deadline=deadline)
    assert result.status_code == 200
    assert seen_timeouts
    assert all(t.read is not None and t.read <= 0.65 for t in seen_timeouts)
    assert all(t.connect is not None and t.connect <= 0.65 for t in seen_timeouts)


def test_index_page_skips_when_deadline_exhausted(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTSEARCH_DB", str(tmp_path / "dl_idx.db"))
    from app.crawler.models import FetchResult
    from app.database import initialize_database
    initialize_database()

    page = FetchResult(
        url="https://slow.example/doc.pdf",
        final_url="https://slow.example/doc.pdf",
        status_code=200,
        content_type="application/pdf",
        html="",
        retrieved_at="2026-12-26T00:00:00+00:00",
        raw_bytes=_make_pdf(["Should be skipped"]),
    )
    doc, failure = discover.index_page(page, deadline=time.monotonic() + 0.05)
    assert doc is None
    assert failure == "deadline"
    assert get_document("https://slow.example/doc.pdf") is None


def test_truncated_pdf_emits_partial_warning_in_inspect_and_open(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTSEARCH_DB", str(tmp_path / "trunc.db"))
    pdf = _make_pdf(["Alpha page 1", "Beta page 2", "Gamma page 3"], title="Long PDF")
    truncated = extract_pdf_document(pdf, "https://example.org/long.pdf", max_pages=1)
    assert TRUNCATION_MARKER.strip() in truncated.content

    with TestClient(app) as client:
        from app.crawler import create_slices
        ingest_document(truncated, create_slices(truncated))

        ins = client.post("/inspect", json={"url": "https://example.org/long.pdf", "query": "Alpha"})
        assert ins.status_code == 200
        assert any(w["code"] == "partial" for w in ins.json()["warnings"])
        slice_id = ins.json()["outline"][0]["slice_id"]

        op = client.post("/open", json={"url": "https://example.org/long.pdf", "slice_id": slice_id})
        assert op.status_code == 200
        assert any(w["code"] == "partial" for w in op.json()["warnings"])
