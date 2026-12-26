"""Return types of the storage layer. Table definitions are in connection.py."""

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class IngestResult:
    url: str
    status: Literal["created", "updated", "unchanged"]
    document_id: int
    slice_count: int  # slices stored for this document after the call
