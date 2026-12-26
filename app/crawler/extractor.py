"""Turn raw HTML into a Document. Metadata is only what the page declares."""

import hashlib
import json
from datetime import datetime, timezone
from urllib.parse import urljoin, urlsplit

import trafilatura
from bs4 import BeautifulSoup

from app.crawler.models import Document

NOISE_TAGS = ["script", "style", "noscript", "template", "nav", "header", "footer",
              "aside", "form", "iframe", "svg"]
PUBLISHED_META = ("article:published_time", "datepublished")
MODIFIED_META = ("article:modified_time", "og:updated_time", "datemodified")


def extract_document(html: str, url: str, retrieved_at: str | None = None) -> Document:
    """Extract readable content and metadata. Never raises on bad HTML."""
    soup = BeautifulSoup(html or "", "html.parser")
    json_ld = _json_ld(soup)
    content = _main_content(html or "", url)

    return Document(
        url=url,
        title=_title(soup),
        published_at=_date(soup, json_ld, PUBLISHED_META, "datePublished"),
        updated_at=_date(soup, json_ld, MODIFIED_META, "dateModified"),
        retrieved_at=retrieved_at or datetime.now(timezone.utc).isoformat(timespec="seconds"),
        content=content,
        content_hash=content_hash(content),
        canonical_url=_canonical(soup, url),
    )


def content_hash(content: str) -> str | None:
    """Same text with different spacing gives the same hash. Empty gives None."""
    normalised = " ".join(content.split())
    if not normalised:
        return None
    return hashlib.sha256(normalised.encode("utf-8", errors="replace")).hexdigest()


def _main_content(html: str, url: str) -> str:
    if not html.strip():
        return ""
    try:
        text = trafilatura.extract(
            html, url=url, output_format="markdown",
            include_comments=False, include_tables=True,
        )
    except Exception:  # third-party parser on untrusted input
        text = None
    if text and text.strip():
        return text.strip()

    # Fallback for pages Trafilatura rejects, such as very short ones.
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(NOISE_TAGS):
        tag.decompose()
    blocks = []
    for tag in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "pre"]):
        if tag.find_parent(["p", "li", "pre"]):
            continue
        if tag.name == "pre":
            text, prefix, suffix = tag.get_text().strip("\n"), "```\n", "\n```"
        else:
            text, suffix = " ".join(tag.get_text(" ").split()), ""
            prefix = "#" * int(tag.name[1]) + " " if tag.name[0] == "h" else ""
            prefix = "- " if tag.name == "li" else prefix
        if text:
            blocks.append(prefix + text + suffix)
    return "\n\n".join(blocks)


def _meta(soup: BeautifulSoup, names: tuple[str, ...]) -> list[str]:
    values = []
    for tag in soup.find_all("meta"):
        key = tag.get("property") or tag.get("name") or tag.get("itemprop") or ""
        if str(key).lower() in names and tag.get("content"):
            values.append(str(tag["content"]).strip())
    return values


def _title(soup: BeautifulSoup) -> str | None:
    candidates = _meta(soup, ("og:title",))
    if soup.title:
        candidates.append(soup.title.get_text())
    if soup.h1:
        candidates.append(soup.h1.get_text(" "))
    for candidate in candidates:
        cleaned = " ".join(candidate.split())
        if cleaned:
            return cleaned[:500]
    return None


def _json_ld(soup: BeautifulSoup) -> list[dict]:
    """Top-level and @graph objects only, so a comment's date is not picked up."""
    objects = []
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.get_text())
        except (ValueError, RecursionError):
            continue
        for item in data if isinstance(data, list) else [data]:
            if isinstance(item, dict):
                graph = item.get("@graph")
                objects.append(item)
                if isinstance(graph, list):
                    objects.extend(node for node in graph if isinstance(node, dict))
    return objects


def _date(soup, json_ld, meta_names, json_key) -> str | None:
    candidates = _meta(soup, meta_names)
    candidates += [item[json_key] for item in json_ld if isinstance(item.get(json_key), str)]
    for candidate in candidates:
        try:
            return datetime.fromisoformat(candidate.strip()).isoformat()
        except ValueError:
            continue
    return None


def _canonical(soup: BeautifulSoup, url: str) -> str | None:
    for link in soup.find_all("link", href=True):
        rel = link.get("rel") or []
        rel = rel.split() if isinstance(rel, str) else rel
        if "canonical" in [value.lower() for value in rel]:
            try:
                target = urljoin(url, str(link["href"]).strip())
                if urlsplit(target).scheme in ("http", "https"):
                    return target
            except ValueError:
                pass
    return None
