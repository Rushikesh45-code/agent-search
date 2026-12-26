"""Exceptions raised by the crawler. Catch CrawlError to handle all of them."""


class CrawlError(Exception):
    """Base class for every crawl failure."""


class InvalidURLError(CrawlError):
    """The URL is malformed or uses a disallowed scheme or port."""


class BlockedDestinationError(CrawlError):
    """The URL points at a non-public address (SSRF protection)."""


class RobotsDisallowedError(CrawlError):
    """robots.txt forbids the fetch, or could not be checked."""


class FetchError(CrawlError):
    """DNS, connection, protocol or redirect failure."""


class FetchTimeoutError(FetchError):
    """A connect, read or total timeout was exceeded."""


class HTTPStatusError(FetchError):
    """The server answered with a non-200 status."""

    def __init__(self, status_code: int, url: str):
        super().__init__(f"HTTP {status_code} for {url}")
        self.status_code = status_code
        self.url = url


class ResponseTooLargeError(CrawlError):
    """The response body is bigger than the configured limit."""


class UnsupportedContentError(CrawlError):
    """The content type or content encoding is not supported."""
