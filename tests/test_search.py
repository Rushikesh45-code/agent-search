from datetime import datetime, timezone

import pytest

from app.database import DatabaseNotInitializedError, ingest_document
from app.search import InvalidFilterError, InvalidQueryError, search_documents
from tests.helpers import page

NOW = datetime(2026, 12, 26, tzinfo=timezone.utc)


def add(db, name, content, **options):
    ingest_document(*page(f"https://example.com/{name}", content, **options), db_path=db)


def search(db, query, **options):
    return search_documents(query, db_path=db, now=NOW, **options)


def names(hits):
    return [hit.url.rsplit("/", 1)[1] for hit in hits]


def test_relevant_match_with_evidence(db):
    add(db, "py", "# Setup\n\nInstalling Python packages.", title="Guide")
    add(db, "cook", "Baking sourdough bread.")
    [hit] = search(db, "how to install python")
    assert names([hit]) == ["py"]
    assert hit.relevance_score == 1.0 and hit.trust_score is None
    assert hit.slices_available == 1
    assert hit.matched_slices[0].heading == "Setup"
    assert "'python'" in hit.fit_reason


def test_no_match_and_weak_match_return_nothing(db):
    add(db, "a", "The kernel scheduler.")
    assert search(db, "volcano") == []
    assert search(db, "kernel volcano eruption lava") == []
    assert search_documents("x", db_path=db) == []


def test_partial_match_is_ranked_lower_and_warned(db):
    add(db, "both", "Redis cache eviction.")
    add(db, "one", "Redis overview.")
    hits = search(db, "redis eviction")
    assert names(hits) == ["both", "one"]
    assert hits[1].relevance_score < hits[0].relevance_score
    assert "Query terms not found: eviction" in hits[1].warnings


def test_ranking_prefers_title_and_frequency(db):
    add(db, "body", "A note mentioning tokio once among many other unrelated words here.",
        title="Notes")
    add(db, "title", "Tokio runtime. Tokio tasks.", title="Tokio")
    add(db, "none", "Nothing relevant.")
    assert names(search(db, "tokio")) == ["title", "body"]


def test_one_result_per_url_and_per_identical_content(db):
    add(db, "multi", "# A\n\nKafka one.\n\n# B\n\nKafka two.\n\n# C\n\nKafka three.")
    add(db, "copy1", "Kafka mirrored text.")
    add(db, "copy2", "Kafka mirrored text.")
    hits = search(db, "kafka", max_slices=2)
    assert sorted(names(hits)) == ["copy1", "multi"]
    multi = next(hit for hit in hits if hit.url.endswith("multi"))
    assert multi.slices_available == 3 and len(multi.matched_slices) == 2


def test_limit(db):
    for index in range(5):
        add(db, f"p{index}", f"Linux page {index}.")
    assert len(search(db, "linux", limit=2)) == 2


@pytest.mark.parametrize("freshness, expected", [
    ("any", ["future", "new", "old", "undated", "updated", "year"]),
    ("past_year", ["new", "updated", "year"]),
    ("latest", ["new", "updated"]),
])
def test_freshness(db, freshness, expected):
    add(db, "new", "Docker new.", published="2026-12-01T10:00:00+05:30")
    add(db, "year", "Docker year.", published="2026-03-01")
    add(db, "old", "Docker old.", published="2020-01-01")
    add(db, "undated", "Docker undated.")
    add(db, "updated", "Docker updated.", published="2020-01-01", updated="2026-12-20")
    add(db, "future", "Docker future.", published="2030-01-01")
    assert sorted(names(search(db, "docker", freshness=freshness))) == expected


@pytest.mark.parametrize("role, winner", [
    ("engineering", "eng"), ("security", "sec"), ("sales", "biz"),
])
def test_roles_change_the_order(db, role, winner):
    add(db, "eng", "Gateway API documentation and configuration code.")
    add(db, "sec", "Gateway vulnerability advisory: authentication attack.")
    add(db, "biz", "Gateway pricing for enterprise customers today.")
    hits = search(db, "gateway", role=role)
    assert names(hits)[0] == winner and len(hits) == 3  # a boost, not a hard filter
    assert f"boosted for {role}" in hits[0].fit_reason


def test_general_role_has_no_boost(db):
    add(db, "a", "Gateway vulnerability.")
    assert "boosted" not in search(db, "gateway")[0].fit_reason


@pytest.mark.parametrize("query", ["", "   ", "!!! ???", "a" * 501, None])
def test_invalid_queries(db, query):
    with pytest.raises(InvalidQueryError):
        search(db, query)


@pytest.mark.parametrize("options", [
    {"role": "admin"}, {"freshness": "week"}, {"limit": 0}, {"limit": 51}, {"max_slices": 0},
])
def test_invalid_filters(db, options):
    with pytest.raises(InvalidFilterError):
        search(db, "linux", **options)


@pytest.mark.parametrize("query", [
    'say "hello', "hello AND OR NOT", "title:hello*", "NEAR(hello)", "hello - ^ +",
])
def test_fts_syntax_in_queries_is_harmless(db, query):
    add(db, "a", "Hello there.")
    search(db, query)


def test_uninitialized_database(tmp_path):
    with pytest.raises(DatabaseNotInitializedError):
        search_documents("linux", db_path=tmp_path / "none.db")


def test_python_docs_queries_and_matched_terms(db):
    add(db, "index", "# Python documentation\n\nWelcome to Python packaging and libraries.",
        title="Python documentation")
    add(db, "venv", "# Virtual Environments\n\nPython applications use isolated packages in a library.",
        title="12. Virtual Environments and Packages")

    python_hits = search(db, "Python", limit=20)
    assert sorted(names(python_hits)) == ["index", "venv"]
    assert all(hit.matched_terms == ("python",) for hit in python_hits)

    venv_hits = search(db, "virtual environments", limit=20)
    assert names(venv_hits) == ["venv"]
    assert venv_hits[0].matched_terms == ("virtual", "environments")

    multi_hits = search(db, "Python virtual packages", limit=20)
    assert names(multi_hits)[0] == "venv"

    stemmed_hits = search(db, "documented", limit=20)
    assert names(stemmed_hits) == ["index"]
    assert stemmed_hits[0].matched_terms == ("documented",)

    assert search(db, "nonexistentqueryxyz", limit=20) == []
