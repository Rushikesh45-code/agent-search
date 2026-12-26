"""Build crawler objects for tests without any network access."""

from app.crawler import Document, create_slices
from app.crawler.extractor import content_hash


def page(url, content, title="Title", published=None, updated=None, **slicing):
    document = Document(url, title, published, updated, "2026-12-26T00:00:00+00:00",
                        content, content_hash(content))
    return document, create_slices(document, **slicing)
