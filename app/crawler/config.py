"""Crawler limits. Pass a CrawlerConfig to crawl_url() to override them."""

from dataclasses import dataclass


@dataclass(frozen=True)
class CrawlerConfig:
    user_agent: str = "AgentSearchBot/0.1 (+https://github.com/Rushikesh45-code/agent-search)"
    robots_agent: str = "AgentSearchBot"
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
