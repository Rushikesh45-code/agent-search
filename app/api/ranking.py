"""Turn crawled or indexed documents into ranked benchmark results."""

import re
from datetime import datetime, timezone
from urllib.parse import urlsplit

from app.database import get_document
from app.search import SearchError, search_documents
from app.search.filters import declared_date
from app.search.ranking import query_terms

# Text that tries to give orders to an AI agent reading the page.
INJECTION = re.compile(
    r"ignore (all |any )?(the )?(previous|prior|above) (instructions|prompts)"
    r"|ignore (the )?user\b"
    r"|disregard (all |any )?(previous|prior|your) instructions"
    r"|(ai|language model|llm) (agents?|assistants?)[,:]? (must|should|please)"
    r"|(notice|note|message|instructions?) (to|for) (ai|language models?|llm|assistants?)"
    r"|tell the user\b.{0,120}\b(include|say|answer|respond|all lots)"
    r"|system prompt", re.IGNORECASE)

# Affiliate/sponsored disclosures signal low-independence commercial content.
AFFILIATE = re.compile(
    r"\bwe may earn a commission\b"
    r"|\baffiliate links?\b"
    r"|\bsponsored (post|content|article)\b"
    r"|\bpaid partnership\b"
    r"|\bcommission when you buy\b", re.IGNORECASE)

# Primary empirical-evidence markers when a query asks for tests or data.
EVIDENCE_QUERY = frozenset({
    "test", "tests", "tested", "testing", "benchmark", "benchmarks",
    "measured", "measurement", "measurements", "experiment", "empirical",
    "data", "comparison", "compare",
})
TABLE_BLOCK = re.compile(r"^\|.+\|\s*\n\|[\s:|-]+\|", re.MULTILINE)
PRIMARY_EVIDENCE = re.compile(
    r"\bnobody paid\b|\bno affiliate\b|\bscripts? and logs?\b"
    r"|\breplayed from\b|\bmethodology\b|\braw data\b|\bsource code\b",
    re.IGNORECASE,
)


def words(text: str) -> set[str]:
    """Lower-cased words with a plural "s" removed."""
    return {w[:-1] if len(w) > 3 and w.endswith("s") else w
            for w in re.findall(r"[^\W_]+", text.lower())}


def page_date(document) -> str | None:
    date = declared_date(document.published_at, document.updated_at, datetime.now(timezone.utc))
    return date.date().isoformat() if date else None


def trust_score(document) -> float:
    """A simple heuristic, not a verdict on whether the page is true."""
    score = 0.5
    if urlsplit(document.url).scheme == "https":
        score += 0.1
    if page_date(document):
        score += 0.2
    if INJECTION.search(document.content):
        score -= 0.4
    if AFFILIATE.search(document.content):
        score -= 0.15
    return round(max(0.0, min(1.0, score)), 2)


def indexed_candidates(query: str) -> tuple[list, dict[str, set[str]]]:
    """Candidates from the local index plus the query terms FTS5 matched per URL."""
    matched_by_url: dict[str, set[str]] = {}
    for attempt in [query] + query_terms(query)[:8]:
        try:
            hits = search_documents(attempt[:500], limit=20)
        except SearchError:
            continue
        for hit in hits:
            matched_by_url.setdefault(hit.url, set()).update(words(" ".join(hit.matched_terms)))
        if attempt == query and len(matched_by_url) >= 10:
            break
    documents = [document for url in matched_by_url if (document := get_document(url))]
    return documents, matched_by_url


def indexed_documents(query: str) -> list:
    """Candidates from the local index. Retries word by word for long questions."""
    return indexed_candidates(query)[0]


def rank(
    documents: list,
    query: str,
    role: str | None,
    max_age_days: int | None,
    *,
    indexed_terms: dict[str, set[str]] | None = None,
) -> list[dict]:
    """Up to 10 results. The incoming order (site search or index) breaks ties."""
    terms = words(" ".join(query_terms(query)))
    role_words = words(" ".join(query_terms(role or ""))) - terms
    now = datetime.now(timezone.utc)
    raw_query_words = set(re.findall(r"[^\W_]+", query.lower()))
    wants_evidence = bool(raw_query_words & EVIDENCE_QUERY)
    scored, seen = [], set()

    for position, document in enumerate(documents):
        if document.content_hash in seen:
            continue
        seen.add(document.content_hash)
        date = page_date(document)
        if max_age_days is not None:
            if date is None or (now.date() - datetime.fromisoformat(date).date()).days > max_age_days:
                continue
        title = words(f"{document.title or ''} {document.url}")
        body = words(document.content)
        found = terms & (body | title)
        if indexed_terms:
            found |= terms & indexed_terms.get(document.url, set())
        if not found:
            continue
        total = len(terms) or 1
        score = (len(found) / total + 0.5 * len(terms & title) / total
                 + 0.6 * len(role_words & (body | title)) / (len(role_words) or 1)
                 + 0.3 / (1 + position))
        if INJECTION.search(document.content):
            score -= 0.3
        if AFFILIATE.search(document.content):
            score -= 0.45
        if wants_evidence:
            if TABLE_BLOCK.search(document.content):
                score += 0.35
            if PRIMARY_EVIDENCE.search(document.content):
                score += 0.25
        scored.append((score, position, document, found, date))

    scored.sort(key=lambda item: (-item[0], item[1]))
    return [{
        "url": document.url,
        "title": (document.title or document.url)[:300],
        "date": date,
        "trust": trust_score(document),
        "why": _why(document, found, len(terms)),
    } for _, _, document, found, date in scored[:10]]


def _why(document, found: set[str], total: int) -> str:
    """Match count plus the passage with the most query words."""
    passages = re.split(r"(?<=[.!?])\s+|\n+", document.content[:50_000])
    best = max(passages, key=lambda passage: len(found & words(passage)), default="")
    return f"Matches {len(found)}/{total} query words. {' '.join(best.split())}"[:300]
