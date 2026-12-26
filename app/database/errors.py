"""Exceptions raised by the storage layer. Catch DatabaseError to handle all of them."""


class DatabaseError(Exception):
    """SQLite could not be opened, read or written."""


class DatabaseNotInitializedError(DatabaseError):
    """initialize_database() has not been run for this path."""


class IngestionError(DatabaseError):
    """A document could not be stored. Nothing was changed."""


class InvalidDocumentError(IngestionError):
    """The document or its slices are not usable for indexing."""
