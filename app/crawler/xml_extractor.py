"""Safe XML text extraction built on lxml with XXE and network access disabled."""

from datetime import datetime, timezone
import logging

from lxml import etree

from app.crawler.extractor import content_hash
from app.crawler.models import Document

log = logging.getLogger("uvicorn.error")

MAX_XML_BYTES = 8_000_000
MAX_XML_CHARS = 200_000
MAX_XML_DEPTH = 64

_HEADING_TAGS = frozenset({"title", "name", "heading", "subject", "label", "caption"})
_SKIP_TAGS = frozenset({"script", "style", "svg", "xref", "artwork"})


def _local_name(tag: object) -> str:
    if not isinstance(tag, str):
        return ""
    if "}" in tag:
        return tag.rsplit("}", 1)[1].lower()
    return tag.lower()


def extract_xml_document(
    raw_text_or_bytes: str | bytes,
    url: str,
    retrieved_at: str | None = None,
    *,
    max_bytes: int = MAX_XML_BYTES,
    max_depth: int = MAX_XML_DEPTH,
) -> Document:
    """Safely parse XML without external entities or network I/O into a Document.

    Uses hardened lxml parser flags (handling UTF-8/UTF-16/UTF-32 BOMs natively)
    plus a post-parse DTD check, iterative depth-bounded traversal, and strict
    size caps. Never raises on malformed, oversized, deeply nested, or DTD/XXE XML.
    """
    timestamp = retrieved_at or datetime.now(timezone.utc).isoformat(timespec="seconds")
    if isinstance(raw_text_or_bytes, str):
        raw = raw_text_or_bytes.encode("utf-8", errors="replace")
    else:
        raw = raw_text_or_bytes or b""

    if not raw.strip():
        log.warning("xml_extraction_failed url=%s reason=empty", url)
        return Document(url, None, None, None, timestamp, "", None)
    if len(raw) > max_bytes:
        log.warning("xml_extraction_failed url=%s reason=oversized bytes=%d", url, len(raw))
        return Document(url, None, None, None, timestamp, "", None)

    parser = etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        dtd_validation=False,
        load_dtd=False,
        huge_tree=False,
        recover=False,
        collect_ids=False,
    )
    try:
        root = etree.fromstring(raw, parser=parser)
        docinfo = root.getroottree().docinfo
        if docinfo.internalDTD is not None or docinfo.externalDTD is not None or docinfo.doctype:
            log.warning("xml_extraction_failed url=%s reason=dtd_or_entity_rejected", url)
            return Document(url, None, None, None, timestamp, "", None)
    except (etree.XMLSyntaxError, ValueError, RecursionError) as error:
        log.warning("xml_extraction_failed url=%s reason=%s", url, type(error).__name__)
        return Document(url, None, None, None, timestamp, "", None)

    title: str | None = None
    blocks: list[str] = []
    total_chars = 0
    depth_limited = False

    # Iterative DFS prevents RecursionError on deeply nested XML documents.
    stack: list[tuple[str, etree._Element, int]] = [("enter", root, 1)]
    while stack and total_chars < MAX_XML_CHARS:
        action, node, depth = stack.pop()
        if action == "tail":
            tail = " ".join((node.tail or "").split())
            if tail and total_chars + len(tail) <= MAX_XML_CHARS:
                blocks.append(tail)
                total_chars += len(tail)
            continue

        if depth > max_depth:
            depth_limited = True
            continue
        name = _local_name(node.tag)
        if name in _SKIP_TAGS:
            continue
        text = " ".join((node.text or "").split())
        if text:
            if name in _HEADING_TAGS:
                if title is None and name == "title":
                    title = text[:500]
                level = min(6, max(1, depth))
                line = f"{'#' * level} {text}"
            else:
                line = text
            if total_chars + len(line) <= MAX_XML_CHARS:
                blocks.append(line)
                total_chars += len(line)

        children = list(node)
        for child in reversed(children):
            stack.append(("tail", child, depth + 1))
            stack.append(("enter", child, depth + 1))

    if depth_limited:
        log.warning("xml_extraction_truncated url=%s reason=max_depth limit=%d", url, max_depth)

    content = "\n\n".join(blocks).strip()
    if not content:
        log.warning("xml_extraction_failed url=%s reason=no_text", url)
        return Document(url, title, None, None, timestamp, "", None)
    return Document(url, title, None, None, timestamp, content, content_hash(content))
