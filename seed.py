"""Crawl pages into the local index: python seed.py URL [URL ...]"""

import sys

from app.api.discover import get_or_crawl
from app.crawler import CrawlError
from app.database import initialize_database

if __name__ == "__main__":
    initialize_database()
    for url in sys.argv[1:]:
        try:
            document = get_or_crawl(url)
            print("indexed" if document else "no readable content:", url)
        except CrawlError as error:
            print(f"skipped {url}: {error}")
