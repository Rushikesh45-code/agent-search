"""Request models for the agent-search/1 contract. Unknown fields are ignored."""

from pydantic import BaseModel, Field


class Freshness(BaseModel):
    max_age_days: int = Field(gt=0)


class Source(BaseModel):
    search_url: str = Field(max_length=2000)


class Account(BaseModel):
    username: str = ""
    password: str = ""
    login_url: str = ""
    cookie: str = ""

    def __repr__(self) -> str:
        return "Account(***)"


class FindRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    role: str | None = Field(default=None, max_length=1000)
    freshness: Freshness | None = None
    source: Source | None = None
    account: Account | None = None


class InspectRequest(BaseModel):
    url: str = Field(max_length=2048)
    query: str = Field(default="", max_length=2000)
    account: Account | None = None


class OpenRequest(BaseModel):
    url: str = Field(max_length=2048)
    slice_id: str = Field(max_length=100)
    account: Account | None = None
