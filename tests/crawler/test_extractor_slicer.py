import pytest

from app.crawler import Document, create_slices, extract_document

URL = "https://example.com/guide"
PARAGRAPH = "This paragraph has enough words to be treated as real article content here."
PAGE = f"""<html><head>
<title>Install Guide</title>
<link rel="canonical" href="/guide/latest">
<meta property="article:published_time" content="2026-01-15T10:00:00Z">
<script type="application/ld+json">{{"@graph": [{{"dateModified": "2026-02-01"}}]}}</script>
<style>.hidden {{ color: red }}</style></head><body>
<nav><a href="/">NAVLINK</a></nav>
<article><h1>Install Guide</h1><p>Intro. {PARAGRAPH}</p>
<h2>Setup</h2><p>Setup. {PARAGRAPH}</p><pre><code>pip install thing
thing --init</code></pre>
<h2>Usage</h2><p>Usage. {PARAGRAPH}</p></article>
<script>var SECRET = 1;</script><footer>FOOTERTEXT</footer></body></html>"""


def document(content, url=URL):
    return Document(url, None, None, None, "2026-12-26T00:00:00+00:00", content, None)


def test_extraction():
    result = extract_document(PAGE, URL)
    assert result.url == URL
    assert result.title == "Install Guide"
    assert result.canonical_url == "https://example.com/guide/latest"
    assert result.published_at == "2026-01-15T10:00:00+00:00"
    assert result.updated_at == "2026-02-01T00:00:00"
    assert "## Setup" in result.content and "pip install thing" in result.content
    for noise in ("NAVLINK", "FOOTERTEXT", "SECRET", "color: red"):
        assert noise not in result.content


def test_missing_metadata_is_none():
    result = extract_document(f"<body><p>{PARAGRAPH}</p></body>", URL)
    assert result.title is None
    assert result.published_at is None and result.updated_at is None
    assert result.canonical_url is None
    assert PARAGRAPH in result.content


def test_unparseable_date_is_not_guessed():
    page = '<meta property="article:published_time" content="last Tuesday"><p>text 2020-01-01</p>'
    assert extract_document(page, URL).published_at is None


@pytest.mark.parametrize("page", ["<div><p>unclosed <b>tags", "<<<>>>", "\x00\x01"])
def test_malformed_html_does_not_raise(page):
    assert extract_document(page, URL).url == URL


def test_content_hashing():
    first = extract_document(f"<p>{PARAGRAPH}</p>", URL)
    spaced = extract_document(f"<p>  {PARAGRAPH}\n\n </p>", "https://example.com/copy")
    different = extract_document(f"<p>Changed. {PARAGRAPH}</p>", URL)
    assert first.content_hash == spaced.content_hash != different.content_hash
    assert len(first.content_hash) == 64


@pytest.mark.parametrize("page", ["", "   ", "<html><body></body></html>"])
def test_empty_content(page):
    result = extract_document(page, URL)
    assert result.content == "" and result.content_hash is None
    assert create_slices(result) == []


def test_heading_based_slicing():
    slices = create_slices(extract_document(PAGE, URL))
    assert [item.heading for item in slices] == ["Install Guide", "Setup", "Usage"]
    assert slices[1].content_type == "mixed"
    assert "pip install thing" in slices[1].content


def test_content_types():
    content = "# A\n- one\n- two\n# B\n| x | y |\n|---|---|\n# C\n```\n# not a heading\n```\n# D\nplain"
    slices = create_slices(document(content))
    assert [item.content_type for item in slices] == ["list", "table", "code", "text"]
    assert [item.heading for item in slices] == ["A", "B", "C", "D"]


def test_slice_order_and_stable_ids():
    content = "\n\n".join(f"Paragraph {n}. " + "word " * 30 for n in range(10))
    first = create_slices(document(content), max_chars=400)
    again = create_slices(document(content), max_chars=400)
    elsewhere = create_slices(document(content, "https://example.com/b"), max_chars=400)
    assert [item.position for item in first] == list(range(len(first)))
    assert len({item.slice_id for item in first}) == len(first) > 1
    assert [item.slice_id for item in first] == [item.slice_id for item in again]
    assert first[0].slice_id != elsewhere[0].slice_id
    assert first[0].content.startswith("Paragraph 0.")


def test_long_paragraph_splits_on_sentences_with_overlap():
    content = " ".join(f"Sentence number {n} ends here." for n in range(40))
    slices = create_slices(document(content), max_chars=200, overlap=60)
    assert all(len(item.content) <= 200 for item in slices)
    assert all(item.content.endswith("here.") for item in slices)
    carried = slices[1].content[:slices[1].content.index(".") + 1]
    assert carried in slices[0].content


@pytest.mark.parametrize("content", [
    "x" * 1000,
    "```\n" + "\n".join(f"line_{n} = {n}" for n in range(100)) + "\n```",
    "\n".join(f"- item number {n}" for n in range(100)),
])
def test_oversized_blocks_respect_the_limit(content):
    slices = create_slices(document(content), max_chars=200)
    assert len(slices) > 1 and all(len(item.content) <= 200 for item in slices)
    if content.startswith("```"):
        assert all(item.content.startswith("```") and item.content.endswith("```") for item in slices)


def test_invalid_slice_settings():
    with pytest.raises(ValueError):
        create_slices(document("text"), max_chars=10)
    with pytest.raises(ValueError):
        create_slices(document("text"), max_chars=200, overlap=200)
