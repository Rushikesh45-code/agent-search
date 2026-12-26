"""Crawler limits. Pass a CrawlerConfig to crawl_url() to override them."""

from dataclasses import dataclass, field
import os
import re

DEFAULT_USER_AGENT = "AgentSearchBot/0.1 (+https://github.com/Rushikesh45-code/agent-search)"
DEFAULT_ROBOTS_AGENT = "AgentSearchBot"
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]+")


def _default_user_agent() -> str:
    """Use sanitized AGENTSEARCH_USER_AGENT when set (e.g. SEC Fair Access format)."""
    raw = os.environ.get("AGENTSEARCH_USER_AGENT", "")
    cleaned = " ".join(_CONTROL_CHARS.sub(" ", raw).split())
    return cleaned or DEFAULT_USER_AGENT


def _derive_robots_agent(user_agent: str) -> str:
    """Derive robots.txt product token from the configured User-Agent."""
    first = user_agent.strip().split(None, 1)[0] if user_agent.strip() else ""
    token = first.split("/", 1)[0].strip()
    return token or DEFAULT_ROBOTS_AGENT


@dataclass(frozen=True)
class CrawlerConfig:
    user_agent: str = field(default_factory=_default_user_agent)
    robots_agent: str = field(default="")
    connect_timeout: float = 5.0
    read_timeout: float = 10.0
    total_timeout: float = 30.0
    max_bytes: int = 2_000_000
    max_redirects: int = 5
    allowed_ports: frozenset[int] = frozenset({80, 443})
    min_host_interval: float = 1.0  # seconds between requests to one host
    max_crawl_delay: float = 10.0  # refuse sites asking for a longer delay
    respect_robots: bool = True
    content_types: frozenset[str] = frozenset({"text/html", "application/xhtml+xml"})

    def __post_init__(self) -> None:
        sanitized_ua = " ".join(_CONTROL_CHARS.sub(" ", self.user_agent or "").split()) or DEFAULT_USER_AGENT
        object.__setattr__(self, "user_agent", sanitized_ua)
        if not self.robots_agent:
            object.__setattr__(self, "robots_agent", _derive_robots_agent(sanitized_ua))
