"""What every browser collector shares: checks, pacing, cache and judging results.

A subclass only loads pages (:meth:`PageCollector._load_many`). It must wait for its
turn before each request and pass each response to :meth:`PageCollector._judge`.
"""

from abc import abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from spyne_gtm.collectors.classify import classify_page
from spyne_gtm.collectors.frontier import crawl_frontier
from spyne_gtm.collectors.gate import FetchGate, GateDecision
from spyne_gtm.core.base import BaseCollector, CollectionResult
from spyne_gtm.core.cache import URL_NAMESPACE, ContentCache, url_key
from spyne_gtm.core.config import AppConfig
from spyne_gtm.core.log import get_logger
from spyne_gtm.core.models import (
    CollectOutcome,
    FetchedPage,
    RawDocument,
    ScrapeJob,
    SourceType,
    content_hash,
)
from spyne_gtm.core.netguard import NetworkPolicy
from spyne_gtm.core.ratelimit import CircuitBreaker, DomainRateLimiter, Refusal

MAX_JSON_BODY = 500_000
MAX_NETWORK_ENTRIES = 500
log = get_logger(__name__)


@dataclass(frozen=True)
class FetchOptions:
    wait_for: str | None = None  # "css:..." or "js:..." condition
    expected_selectors: tuple[str, ...] = ()
    scroll: bool = True
    load_more: bool = True
    capture_network: bool = True
    use_cache: bool = True

    @classmethod
    def from_job(cls, job: ScrapeJob) -> "FetchOptions":
        return cls(
            wait_for=job.params.get("wait_for"),
            expected_selectors=tuple(job.params.get("expected_selectors", ())),
        )

    def cache_params(self, collector: str) -> dict[str, Any]:
        return {
            "collector": collector,
            "wait_for": self.wait_for,
            "expected": list(self.expected_selectors),
            "scroll": self.scroll,
            "load_more": self.load_more,
            "network": self.capture_network,
        }


class HostRefused(Exception):
    """The circuit breaker forbids a request to this host now."""

    def __init__(self, refusal: Refusal) -> None:
        super().__init__(refusal.reason)
        self.refusal = refusal


async def block_private_requests(network: NetworkPolicy, route: Any) -> None:
    """Playwright route handler: abort requests to private addresses."""
    parts = urlsplit(route.request.url)
    if parts.scheme in {"http", "https"} and not await network.is_public(parts.hostname or ""):
        log.warning("blocked_private_request", host=parts.hostname)
        await route.abort()
        return
    await route.fallback()


def to_document(page: FetchedPage, *, job_id: str | None = None) -> RawDocument:
    return RawDocument(
        url=page.final_url,
        source=SourceType.WEB,
        fetched_at=page.fetched_at,
        content_markdown=page.markdown,
        html_hash=content_hash(page.html),
        status_code=page.status_code,
        collector_used=page.collector,
        fallback_trail=page.fallback_trail,
        job_id=job_id,
    )


def to_result(pages: Sequence[FetchedPage], job: ScrapeJob) -> CollectionResult:
    """The first page decides the job's outcome; every good page becomes a document."""
    first = pages[0]
    return CollectionResult(
        outcome=first.outcome,
        reason=first.reason,
        retry_after_seconds=first.retry_after_seconds,
        fallback_trail=first.fallback_trail,
        documents=[
            to_document(page, job_id=job.id) for page in pages if page.outcome is CollectOutcome.OK
        ],
    )


class PageCollector(BaseCollector):
    def __init__(
        self,
        config: AppConfig,
        gate: FetchGate,
        limiter: DomainRateLimiter,
        breaker: CircuitBreaker,
        cache: ContentCache | None = None,
    ) -> None:
        self._config = config
        self._gate = gate
        self._limiter = limiter
        self._breaker = breaker
        self._cache = cache

    # -- fetching -------------------------------------------------------

    async def fetch_many(
        self,
        urls: Sequence[str],
        options: FetchOptions | None = None,
        *,
        session_id: str | None = None,
    ) -> list[FetchedPage]:
        """Fetch pages, returned in input order. Failures are outcomes, not exceptions.

        With ``session_id`` the pages load one after another in the same tab.
        """
        options = options or FetchOptions()
        pages: dict[str, FetchedPage] = {}
        pending: list[str] = []
        delays: dict[str, float] = {}  # robots.txt Crawl-delay per host
        for url in dict.fromkeys(urls):
            decision = await self._gate.check(url)
            if not decision.allowed:
                pages[url] = self._refused(url, decision)
                continue
            if cached := await self._read_cache(url, options):
                pages[url] = cached
                continue
            if decision.crawl_delay:
                delays[urlsplit(url).hostname or ""] = decision.crawl_delay
            pending.append(url)

        if pending:
            loaded = await self._load_many(pending, options, delays, session_id)
            for url, page in zip(pending, loaded, strict=True):
                pages[url] = page
                await self._to_cache(url, options, page)
        for page in pages.values():
            log.info(
                "page",
                collector=self.name,
                url=page.url,
                outcome=page.outcome.value,
                reason=page.reason,
                cached=page.from_cache,
            )
        return [pages[url] for url in urls]

    @abstractmethod
    async def _load_many(
        self,
        urls: list[str],
        options: FetchOptions,
        delays: dict[str, float],
        session_id: str | None,
    ) -> list[FetchedPage]:
        """Load pages that passed every check, returned in input order."""

    async def cached(self, url: str, options: FetchOptions | None = None) -> FetchedPage | None:
        """A stored page, if the URL is still allowed and one exists."""
        if not (await self._gate.check(url)).allowed:
            return None
        return await self._read_cache(url, options or FetchOptions())

    async def crawl_site(
        self,
        start_url: str,
        options: FetchOptions | None = None,
        *,
        max_depth: int | None = None,
        max_pages: int | None = None,
    ) -> list[FetchedPage]:
        return await crawl_frontier(
            lambda urls: self.fetch_many(urls, options),
            self._config.settings.crawl,
            start_url,
            max_depth=max_depth,
            max_pages=max_pages,
        )

    # -- politeness and judgement ---------------------------------------

    async def _wait_turn(self, url: str, delays: dict[str, float]) -> None:
        """Wait until a request to the URL's host is allowed, or raise ``HostRefused``."""
        host = urlsplit(url).hostname or ""
        if refusal := self._breaker.refusal(host):
            raise HostRefused(refusal)
        await self._limiter.acquire(host, SourceType.WEB, crawl_delay=delays.get(host))
        # The circuit may have opened while this request waited.
        if refusal := self._breaker.admit(host):
            raise HostRefused(refusal)

    def _report_status(self, url: str, status: int, retry_after: float | None = None) -> None:
        """Tell the breaker about an error status. Success is judged from the content."""
        host = urlsplit(url).hostname or ""
        reason = f"HTTP {status}"
        if status in (401, 403):
            self._breaker.blocked(host, SourceType.WEB, reason)
        elif status == 429 or status >= 500:
            self._breaker.failure(host, SourceType.WEB, reason, retry_after=retry_after)

    async def _judge(
        self,
        url: str,
        options: FetchOptions,
        *,
        status: int | None,
        html: str,
        final_url: str,
        error: str = "",
        retry_after: float | None = None,
        reported: bool = False,
    ) -> FetchedPage:
        """Turn one response into a page and record its effect on the host.

        ``reported`` means :meth:`_report_status` already saw this error status.
        """
        host = urlsplit(url).hostname or ""
        if final_url != url:
            decision = await self._gate.check(final_url)
            if not decision.allowed:
                # Content from a disallowed destination is discarded.
                self._breaker.success(host)
                page = self._refused(url, decision)
                page.reason = f"redirected to a refused URL: {decision.reason}"
                return page
        if status is None and html:
            error = "no HTTP response was observed for this page"
        outcome, reason = classify_page(
            status, html, error=error, expected_selectors=options.expected_selectors
        )
        if status is not None and not reported:
            self._report_status(url, status, retry_after)
        if status is None:
            self._breaker.failure(host, SourceType.WEB, reason)
        elif outcome is CollectOutcome.BLOCKED:
            if status not in (401, 403):
                # A challenge page counts against the host like a refusal.
                self._breaker.blocked(host, SourceType.WEB, reason)
        elif status < 500 and status != 429:
            self._breaker.success(host)
        return FetchedPage(
            url=url,
            final_url=final_url,
            outcome=outcome,
            reason=reason,
            status_code=status if status is not None and 100 <= status <= 599 else None,
            html=html,
            collector=self.name,
            retry_after_seconds=retry_after,
        )

    def _empty(self, url: str, outcome: CollectOutcome, reason: str) -> FetchedPage:
        return FetchedPage(
            url=url, final_url=url, outcome=outcome, reason=reason, collector=self.name
        )

    def _refused(self, url: str, decision: GateDecision) -> FetchedPage:
        return self._empty(url, decision.outcome, decision.reason)

    def _not_requested(self, url: str, refusal: Refusal) -> FetchedPage:
        outcome = CollectOutcome.BLOCKED if refusal.blocked else CollectOutcome.UNAVAILABLE
        page = self._empty(url, outcome, f"not requested: {refusal.reason}")
        page.retry_after_seconds = refusal.retry_after_seconds
        return page

    # -- cache ----------------------------------------------------------

    async def _read_cache(self, url: str, options: FetchOptions) -> FetchedPage | None:
        if self._cache is None or not options.use_cache:
            return None
        hit = await self._cache.get(url_key(url, options.cache_params(self.name)))
        if hit is None:
            return None
        page = FetchedPage.model_validate_json(hit.value)
        # Rules may have changed since the page was stored.
        if page.final_url != url and not (await self._gate.check(page.final_url)).allowed:
            return None
        page.from_cache = True
        return page

    async def _to_cache(self, url: str, options: FetchOptions, page: FetchedPage) -> None:
        if self._cache is None or not options.use_cache or page.outcome is not CollectOutcome.OK:
            return
        await self._cache.set(
            url_key(url, options.cache_params(self.name)),
            page.model_dump_json(),
            namespace=URL_NAMESPACE,
            ttl_seconds=self._config.settings.cache.url_ttl_seconds,
        )

    # -- collector interface --------------------------------------------

    def supports(self, job: ScrapeJob) -> bool:
        return job.source_type is SourceType.WEB

    async def collect(self, job: ScrapeJob) -> CollectionResult:
        """Params: ``deep`` (bool), ``wait_for`` (str), ``expected_selectors`` (list)."""
        options = FetchOptions.from_job(job)
        if job.params.get("deep"):
            pages = await self.crawl_site(job.target, options)
        else:
            pages = await self.fetch_many([job.target], options)
        return to_result(pages, job)
