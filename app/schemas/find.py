
from typing import Literal
from pydantic import BaseModel, Field


class FindRequest(BaseModel):
    query: str = Field(min_length=2, max_length=500)
    role: Literal[
        "engineering",
        "security",
        "sales",
        "general"
    ] = "general"
    freshness: Literal[
        "latest",
        "any",
        "past_year"
    ] = "any"
    limit: int = Field(default=10, ge=1, le=50)


class SearchResult(BaseModel):
    url: str
    title: str
    relevance_score: float
    trust_score: float
    published_at: str | None = None
    fit_reason: str
    warnings: list[str] = []
    slices_available: int = 0


class FindResponse(BaseModel):
    query: str
    results: list[SearchResult]
    total: int
