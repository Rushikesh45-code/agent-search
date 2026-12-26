"""AgentSearch retrieval over the local FTS5 index. No external search API."""

from app.search.engine import SearchHit, SliceHit, search_documents
from app.search.errors import InvalidFilterError, InvalidQueryError, SearchError

__all__ = [
    "InvalidFilterError", "InvalidQueryError", "SearchError", "SearchHit", "SliceHit",
    "search_documents",
]
