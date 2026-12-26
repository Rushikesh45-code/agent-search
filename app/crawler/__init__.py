"""AgentSearch crawler: URL -> fetch -> extract -> slice.

Importing this package does not start FastAPI and does not touch a database.
"""

from app.crawler.config import CrawlerConfig
from app.crawler.errors import (
    BlockedDestinationError,
    CrawlError,
    FetchError,
    FetchTimeoutError,
    HTTPStatusError,
    InvalidURLError,
    ResponseTooLargeError,
    RobotsDisallowedError,
    UnsupportedContentError,
)
from app.crawler.extractor import extract_document
from app.crawler.fetcher import crawl_url
from app.crawler.models import Document, FetchResult, Slice
from app.crawler.pdf_extractor import extract_pdf_document
from app.crawler.slicer import create_slices
from app.crawler.xml_extractor import extract_xml_document


def crawl_document(url: str, config: CrawlerConfig | None = None) -> tuple[Document, list[Slice]]:
    """Run the whole pipeline for one URL. Document.url is the post-redirect URL."""
    page = crawl_url(url, config)
    document = extract_document(page.html, page.final_url, retrieved_at=page.retrieved_at)
    return document, create_slices(document)


__all__ = [
    "BlockedDestinationError", "CrawlError", "CrawlerConfig", "Document", "FetchError",
    "FetchResult", "FetchTimeoutError", "HTTPStatusError", "InvalidURLError",
    "ResponseTooLargeError", "RobotsDisallowedError", "Slice", "UnsupportedContentError",
    "crawl_document", "crawl_url", "create_slices", "extract_document",
    "extract_pdf_document", "extract_xml_document",
]
