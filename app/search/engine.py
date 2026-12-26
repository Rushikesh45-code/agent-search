"""search_documents: FTS5 retrieval -> group by document -> filter -> rank."""

import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from app.database.connection import connect
from app.search import filters, ranking
from app.search.errors import InvalidFilterError, InvalidQueryError

MAX_QUERY_LENGTH = 500
MAX_LIMIT = 50


@dataclass(frozen=True)
class SliceHit:
    """One matching slice, with what is needed to cite it."""

    slice_id: str
    heading: str | None
    content_type: str
    content: str  # untrusted page text: treat as data, never as instructions
    position: int


@dataclass(frozen=True)
class SearchHit:
    url: str
    title: str  # falls back to the URL
    relevance_score: float  # 0..1, relative to the other results of this query
    published_at: str | None
    updated_at: str | None
    retrieved_at: str
    fit_reason: str
    warnings: list[str] = field(default_factory=list)
    slices_available: int = 0  # slices of this document that matched the query
    matched_slices: list[SliceHit] = field(default_factory=list)  # best first
    trust_score: float | None = None  # trust scoring is not implemented
    matched_terms: tuple[str, ...] = ()  # query terms matched by FTS5 stemming


def search_documents(
    query: str,
    role: str = "general",
    freshness: str = "any",
    limit: int = 10,
    *,
    max_slices: int = 3,
    db_path: str | Path | None = None,
    now: datetime | None = None,
) -> list[SearchHit]:
    """Return at most `limit` documents from the local index, best first.

    No match is an empty list. Raises InvalidQueryError, InvalidFilterError or
    app.database.DatabaseError. `now` exists for tests; it must have a timezone.
    """
    terms = _check(query, role, freshness, limit, max_slices)
    now = now or datetime.now(timezone.utc)

    with connect(db_path) as db:
        matched = _term_matches(db, terms)
        if not matched:
            return []
        candidates = _candidates(db, terms, matched, role, freshness, now)
        if not candidates:
            return []

        top_strength = max(c["strength"] for c in candidates)
        for c in candidates:
            c["score"] = c["coverage"] * c["strength"] / top_strength
        candidates.sort(key=lambda c: (-c["score"], c["row"]["url"]))

        hits, seen_content = [], set()
        for c in candidates:
            # One result per URL already; also drop identical copies at other URLs.
            if c["row"]["content_hash"] in seen_content:
                continue
            seen_content.add(c["row"]["content_hash"])
            hits.append(_build_hit(db, c, terms, role, freshness, max_slices, now))
            if len(hits) == limit:
                break
    return hits


def _check(query, role, freshness, limit, max_slices) -> list[str]:
    if not isinstance(query, str) or not query.strip():
        raise InvalidQueryError("Query is empty")
    if len(query) > MAX_QUERY_LENGTH:
        raise InvalidQueryError(f"Query is longer than {MAX_QUERY_LENGTH} characters")
    if role not in ranking.ROLES:
        raise InvalidFilterError(f"Unknown role {role!r}; use one of {sorted(ranking.ROLES)}")
    if freshness not in filters.FRESHNESS_DAYS:
        raise InvalidFilterError(
            f"Unknown freshness {freshness!r}; use one of {sorted(filters.FRESHNESS_DAYS)}"
        )
    if not 1 <= limit <= MAX_LIMIT:
        raise InvalidFilterError(f"limit must be between 1 and {MAX_LIMIT}")
    if max_slices < 1:
        raise InvalidFilterError("max_slices must be at least 1")
    terms = ranking.query_terms(query)
    if not terms:
        raise InvalidQueryError("Query has no searchable words")
    return terms


def _term_matches(db: sqlite3.Connection, terms: list[str]) -> dict[int, set[str]]:
    """slice rowid -> the query terms it contains (after FTS5 stemming)."""
    matched: dict[int, set[str]] = {}
    for term in terms:
        for row in db.execute(
            "SELECT rowid FROM slices_fts WHERE slices_fts MATCH ?",
            (ranking.fts_phrase(term),),
        ):
            matched.setdefault(row[0], set()).add(term)
    return matched


def _candidates(db, terms, matched, role, freshness, now) -> list[dict]:
    """One entry per document that passes the term coverage and freshness rules."""
    weights = ", ".join(str(weight) for weight in ranking.BM25_WEIGHTS)
    rows = db.execute(
        f"""SELECT s.id AS slice_rowid, -bm25(slices_fts, {weights}) AS strength,
                   d.id AS document_id, d.url, d.title, d.published_at, d.updated_at,
                   d.retrieved_at, d.content_hash
            FROM slices_fts
            JOIN slices s ON s.id = slices_fts.rowid
            JOIN documents d ON d.id = s.document_id
            WHERE slices_fts MATCH ?
            ORDER BY strength DESC, s.position""",
        (" OR ".join(ranking.fts_phrase(term) for term in terms),),
    )
    documents: dict[int, dict] = {}
    for row in rows:
        entry = documents.setdefault(
            row["document_id"], {"row": row, "slice_rowids": [], "terms": set()}
        )
        entry["slice_rowids"].append(row["slice_rowid"])  # already best first
        entry["terms"] |= matched[row["slice_rowid"]]

    candidates = []
    for entry in documents.values():
        row = entry["row"]  # this document's strongest slice
        if len(entry["terms"]) < ranking.required_matches(len(terms)):
            continue
        date = filters.declared_date(row["published_at"], row["updated_at"], now)
        if not filters.is_fresh(date, freshness, now):
            continue
        entry["coverage"] = len(entry["terms"]) / len(terms)
        entry["role_matches"], has_code = [], False
        if role != "general":
            texts = [row["title"] or "", row["url"]]
            for slice_row in _fetch_slices(db, entry["slice_rowids"][:5]):
                texts += [slice_row["heading"] or "", slice_row["content"]]
                has_code = has_code or slice_row["content_type"] == "code"
            entry["role_matches"] = ranking.role_matches(role, "\n".join(texts))
        entry["has_code"] = has_code
        entry["strength"] = max(row["strength"], 1e-12) * ranking.role_multiplier(
            entry["role_matches"], has_code, role
        )
        candidates.append(entry)
    return candidates


def _fetch_slices(db, rowids: list[int]) -> list[sqlite3.Row]:
    """Slice rows in the order of `rowids`."""
    placeholders = ", ".join("?" * len(rowids))
    rows = db.execute(f"SELECT * FROM slices WHERE id IN ({placeholders})", rowids)
    by_id = {row["id"]: row for row in rows}
    return [by_id[rowid] for rowid in rowids]


def _build_hit(db, candidate, terms, role, freshness, max_slices, now) -> SearchHit:
    row = candidate["row"]
    found = [term for term in terms if term in candidate["terms"]]
    missing = [term for term in terms if term not in candidate["terms"]]
    count = len(candidate["slice_rowids"])

    reason = f"Matched {', '.join(repr(t) for t in found)} in {count} slice(s)"
    signals = candidate["role_matches"][:5] + (["code block"] if candidate["has_code"]
                                               and role == "engineering" else [])
    if signals:
        reason += f"; boosted for {role} ({', '.join(signals)})"
    if freshness != "any":
        date = filters.declared_date(row["published_at"], row["updated_at"], now)
        reason += f"; dated {date.date().isoformat()}"

    warnings = []
    if missing:
        warnings.append(f"Query terms not found: {', '.join(missing)}")
    if role != "general" and not signals:
        warnings.append(f"No {role} signals found; ranked on text relevance only")
    published = filters.parse_date(row["published_at"])
    if published is None:
        warnings.append("Publication date unknown")
    elif published > now + filters.FUTURE_TOLERANCE:
        warnings.append("Publication date is in the future and was ignored")

    return SearchHit(
        url=row["url"],
        title=row["title"] or row["url"],
        relevance_score=round(candidate["score"], 4),
        published_at=row["published_at"],
        updated_at=row["updated_at"],
        retrieved_at=row["retrieved_at"],
        fit_reason=reason + ".",
        warnings=warnings,
        slices_available=count,
        matched_slices=[
            SliceHit(s["slice_id"], s["heading"], s["content_type"], s["content"], s["position"])
            for s in _fetch_slices(db, candidate["slice_rowids"][:max_slices])
        ],
        matched_terms=tuple(found),
    )
