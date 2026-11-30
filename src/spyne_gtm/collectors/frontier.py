"""Bounded best-first crawl of one site, over any page fetcher.

This replaces Crawl4AI's deep-crawl strategies. In 0.9.6 those count only successful
pages against ``max_pages``, so failed requests are unbounded, and they skip link
discovery on pages the block heuristic wrongly rejects.
"""

import heapq
import itertools
from collections.abc import Awaitable, Callable, Sequence

from spyne_gtm.core.config import CrawlSettings
from spyne_gtm.core.models import CollectOutcome, FetchedPage
from spyne_gtm.core.urls import domain_matches, normalize_domain, normalize_url
from spyne_gtm.extractors.pages import PageType, classify_url, is_asset_url

_PRIORITY = {
    PageType.INVENTORY: 50,
    # Vehicle pages feed the photo audit, the main goal, so they outrank most pages.
    PageType.VDP: 45,
    PageType.TEAM: 40,
    PageType.ABOUT: 30,
    PageType.CONTACT: 30,
    PageType.CAREERS: 25,
    PageType.OTHER: 0,
}
#: A listing page already queued under another query string (price or body filters).
_LISTING_VARIANT = 2


def _path_key(url: str) -> str:
    """The address without its query, so filter and mode variants count as one page."""
    return url.split("?", 1)[0].split("#", 1)[0].rstrip("/")


async def crawl_frontier(
    fetch: Callable[[Sequence[str]], Awaitable[list[FetchedPage]]],
    crawl: CrawlSettings,
    start_url: str,
    *,
    max_depth: int | None = None,
    max_pages: int | None = None,
) -> list[FetchedPage]:
    """Crawl one site, most useful pages first.

    ``max_pages`` limits URLs attempted, including failures and refusals.
    Only the start domain (after its redirect) and its subdomains are followed.
    """
    max_depth = crawl.max_depth if max_depth is None else max_depth
    max_pages = crawl.max_pages_per_domain if max_pages is None else max_pages
    order = itertools.count()
    queue: list[tuple[int, int, int, str]] = [(0, 0, next(order), start_url)]
    seen: set[str] = set()
    pages: list[FetchedPage] = []
    site: str | None = None
    vdp_queued = 0
    vdp_paths: set[str] = set()
    listing_paths: set[str] = set()

    while queue and len(pages) < max_pages:
        size = min(crawl.concurrency, max_pages - len(pages))
        batch = [heapq.heappop(queue) for _ in range(min(size, len(queue)))]
        fetched = await fetch([item[3] for item in batch])
        for (_, depth, _, _), page in zip(batch, fetched, strict=True):
            page.depth = depth
            pages.append(page)
            if depth >= max_depth or page.outcome not in (
                CollectOutcome.OK,
                CollectOutcome.INCOMPLETE,
            ):
                continue
            # A page with content passed the gate, so both URLs are valid.
            if site is None:
                site = normalize_domain(page.final_url)
                seen.update((normalize_url(page.url), normalize_url(page.final_url)))
            for link in page.links:
                try:
                    target = normalize_url(link.url)
                    host = normalize_domain(target)
                except ValueError:
                    continue
                if target in seen or not domain_matches(host, site) or is_asset_url(target):
                    continue
                kind = classify_url(target, link.text)
                priority = _PRIORITY[kind]
                if kind is PageType.VDP:
                    # One car is one sample, whatever "?mode=photos" variant links to it.
                    if vdp_queued >= crawl.vdp_sample_size or _path_key(target) in vdp_paths:
                        continue
                    vdp_paths.add(_path_key(target))
                    vdp_queued += 1
                elif kind is PageType.INVENTORY:
                    if _path_key(target) in listing_paths:
                        priority = _LISTING_VARIANT
                    listing_paths.add(_path_key(target))
                seen.add(target)
                score = priority - (depth + 1)
                heapq.heappush(queue, (-score, depth + 1, next(order), target))
    return pages
