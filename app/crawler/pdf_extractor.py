"""Bounded, safe PDF text extraction built on PyMuPDF."""

from datetime import datetime, timezone
import logging
import time

import pymupdf

from app.crawler.extractor import content_hash
from app.crawler.models import Document

log = logging.getLogger("uvicorn.error")

MAX_PDF_BYTES = 8_000_000
MAX_PDF_PAGES = 25
MAX_PDF_SECONDS = 4.0
MAX_PDF_CHARS = 200_000
TRUNCATION_MARKER = "\n\n[PDF truncated: extraction limit reached]"


def extract_pdf_document(
    raw_bytes: bytes,
    url: str,
    retrieved_at: str | None = None,
    *,
    max_bytes: int = MAX_PDF_BYTES,
    max_pages: int = MAX_PDF_PAGES,
    max_seconds: float = MAX_PDF_SECONDS,
) -> Document:
    """Extract readable page-bounded text from PDF bytes into a Document.

    Never raises on empty, encrypted, malformed, or oversized PDFs; returns a
    Document with empty content and content_hash=None when unusable.
    """
    timestamp = retrieved_at or datetime.now(timezone.utc).isoformat(timespec="seconds")
    if not raw_bytes:
        log.warning("pdf_extraction_failed url=%s reason=empty", url)
        return Document(url, None, None, None, timestamp, "", None)
    if len(raw_bytes) > max_bytes:
        log.warning("pdf_extraction_failed url=%s reason=oversized bytes=%d", url, len(raw_bytes))
        return Document(url, None, None, None, timestamp, "", None)

    deadline = time.monotonic() + max(0.1, max_seconds)
    doc = None
    try:
        doc = pymupdf.open(stream=raw_bytes, filetype="pdf")
        if getattr(doc, "needs_pass", False):
            log.warning("pdf_extraction_failed url=%s reason=encrypted", url)
            return Document(url, None, None, None, timestamp, "", None)

        metadata = doc.metadata or {}
        raw_title = (metadata.get("title") or "").strip()
        title = " ".join(raw_title.split())[:500] or None

        total_pages = len(doc)
        pages_to_read = min(total_pages, max_pages)
        sections: list[str] = []
        total_chars = 0
        truncated = total_pages > max_pages

        for index in range(pages_to_read):
            if time.monotonic() >= deadline:
                truncated = True
                log.warning("pdf_extraction_truncated url=%s reason=timeout page=%d/%d",
                            url, index, total_pages)
                break
            text = (doc[index].get_text("text") or "").strip()
            if not text:
                continue
            section = f"## Page {index + 1}\n\n{text}"
            if total_chars + len(section) > MAX_PDF_CHARS:
                remaining = max(0, MAX_PDF_CHARS - total_chars)
                if remaining > 0:
                    sections.append(section[:remaining])
                truncated = True
                break
            sections.append(section)
            total_chars += len(section)

        content = "\n\n".join(sections).strip()
        if not content:
            log.warning("pdf_extraction_failed url=%s reason=no_text pages=%d", url, total_pages)
            return Document(url, title, None, None, timestamp, "", None)
        if truncated:
            content += TRUNCATION_MARKER
        return Document(url, title, None, None, timestamp, content, content_hash(content))
    except Exception as error:
        log.warning("pdf_extraction_failed url=%s reason=%s", url, type(error).__name__)
        return Document(url, None, None, None, timestamp, "", None)
    finally:
        if doc is not None:
            try:
                doc.close()
            except Exception:
                pass
