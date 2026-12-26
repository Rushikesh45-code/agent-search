"""Freshness filtering, based only on dates the page declared."""

from datetime import datetime, timedelta, timezone

# Maximum age in days; None means no limit.
FRESHNESS_DAYS = {"latest": 90, "past_year": 365, "any": None}
# Dates have no reliable timezone, so allow this much "future" before distrusting one.
FUTURE_TOLERANCE = timedelta(days=2)


def parse_date(value: str | None) -> datetime | None:
    """Parse an ISO 8601 string; a value without a timezone is read as UTC."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def declared_date(published_at: str | None, updated_at: str | None,
                  now: datetime) -> datetime | None:
    """Newest believable publication or update date. Retrieval time never counts."""
    dates = [date for value in (published_at, updated_at)
             if (date := parse_date(value)) and date <= now + FUTURE_TOLERANCE]
    return max(dates, default=None)


def is_fresh(date: datetime | None, freshness: str, now: datetime) -> bool:
    days = FRESHNESS_DAYS[freshness]
    if days is None:
        return True
    return date is not None and now - date <= timedelta(days=days)
