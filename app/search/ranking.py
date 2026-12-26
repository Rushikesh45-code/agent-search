"""Query processing and scoring. Deliberately simple enough to explain."""

import math
import re

# bm25() column weights, in slices_fts column order: title, heading, content.
BM25_WEIGHTS = (3.0, 2.0, 1.0)
# A role can raise a result's strength by at most this fraction.
ROLE_BOOST = 0.5
ROLE_SIGNALS_FOR_FULL_BOOST = 3
MAX_TERMS = 32

STOPWORDS = frozenset("""
a an and are as at be been but by can could did do does for from had has have how
i if in into is it its may me my of on or our should so than that the their them
then there these they this those to was we were what when where which who why
will with would you your
""".split())

# Keyword lists, not a classifier. Matched as whole words in title, heading, URL
# and matching text; a trailing "s" is also accepted.
ROLE_TERMS = {
    "engineering": (
        "api", "sdk", "documentation", "docs", "implementation", "architecture",
        "install", "installation", "configuration", "code", "function", "library",
        "framework", "database", "deployment", "performance", "debug", "endpoint",
    ),
    "security": (
        "security", "vulnerability", "vulnerabilities", "cve", "exploit", "attack",
        "threat", "authentication", "authorization", "encryption", "tls", "patch",
        "advisory", "compliance", "malware", "injection", "firewall", "breach",
    ),
    "sales": (
        "pricing", "price", "customer", "product", "plan", "enterprise", "business",
        "roi", "case study", "case studies", "revenue", "market", "subscription",
        "demo", "buyer", "cost", "license", "testimonial",
    ),
    "general": (),
}
ROLES = frozenset(ROLE_TERMS)


def query_terms(query: str) -> list[str]:
    """Lower-cased words of the query, without stopwords or repeats.

    A query made only of stopwords keeps them, so it can still be searched.
    """
    words = list(dict.fromkeys(re.findall(r"[^\W_]+", query.lower())))
    meaningful = [word for word in words if word not in STOPWORDS]
    return (meaningful or words)[:MAX_TERMS]


def fts_phrase(term: str) -> str:
    """Quote a term so user input is never read as FTS5 syntax."""
    return '"' + term.replace('"', '""') + '"'


def required_matches(term_count: int) -> int:
    """A document must contain at least half of the query terms."""
    return math.ceil(term_count / 2)


def role_matches(role: str, text: str) -> list[str]:
    lowered = text.lower()
    return [term for term in ROLE_TERMS[role]
            if re.search(rf"(?<![a-z0-9]){re.escape(term)}s?(?![a-z0-9])", lowered)]


def role_multiplier(matches: list[str], has_code: bool, role: str) -> float:
    signals = len(matches) + (1 if role == "engineering" and has_code else 0)
    return 1.0 + ROLE_BOOST * min(1.0, signals / ROLE_SIGNALS_FOR_FULL_BOOST)
