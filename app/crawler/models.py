"""Data objects returned by the crawler. Plain dataclasses, no FastAPI or database code."""

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class FetchResult:
    url: str  # URL that was requested
    final_url: str  # URL after redirects
    status_code: int
    content_type: str
    html: str
    retrieved_at: str  # ISO 8601, UTC
    raw_bytes: bytes = b""  # preserved for binary types (e.g. application/pdf)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class Document:
    url: str
    title: str | None
    published_at: str | None
    updated_at: str | None
    retrieved_at: str
    content: str  # Markdown-style text; "" when nothing readable was found
    content_hash: str | None  # SHA-256 of whitespace-normalised content
    canonical_url: str | None = None  # declared by the page, so untrusted

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class Slice:
    slice_id: str
    document_url: str
    heading: str | None
    content_type: str  # "text" | "code" | "list" | "table" | "mixed"
    content: str
    position: int  # 0-based order within the document

    def to_dict(self) -> dict:
        return asdict(self)
