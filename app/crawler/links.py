"""Find result links in a site's search response, which may be HTML or JSON."""

import json
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

URL_KEYS = {"url", "href", "link", "path", "permalink"}


def extract_links(body: str, base_url: str, content_type: str = "text/html") -> list[tuple[str, str]]:
    """Return unique same-host (url, label) pairs in the order they appear."""
    if "json" in content_type:
        try:
            found = list(_walk(json.loads(body)))
        except (ValueError, RecursionError):
            found = []
    else:
        soup = BeautifulSoup(body, "html.parser")
        for tag in soup(["nav", "header", "footer", "script", "style"]):
            tag.decompose()
        found = [(a["href"], " ".join(a.get_text(" ").split())) for a in soup.find_all("a", href=True)]

    base = urlsplit(base_url)
    links: dict[str, str] = {}
    for href, label in found:
        try:
            url = urljoin(base_url, str(href).strip()).split("#")[0]
            parts = urlsplit(url)
        except ValueError:
            continue
        if (parts.scheme in ("http", "https") and parts.netloc == base.netloc
                and parts.path not in (base.path, "/", "")):
            links.setdefault(url, label)
    return list(links.items())


def _walk(node):
    if isinstance(node, list):
        for item in node:
            yield from _walk(item)
    elif isinstance(node, dict):
        label = str(node.get("title") or node.get("name") or "")
        for key, value in node.items():
            if key.lower() in URL_KEYS and isinstance(value, str):
                yield value, label
            else:
                yield from _walk(value)
