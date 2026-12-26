"""Bad input to search_documents. Storage failures raise app.database.DatabaseError."""


class SearchError(ValueError):
    """Base class for invalid search requests."""


class InvalidQueryError(SearchError):
    """The query is empty, too long or has nothing searchable in it."""


class InvalidFilterError(SearchError):
    """Unknown role or freshness value, or a limit out of range."""
