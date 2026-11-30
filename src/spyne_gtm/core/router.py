"""Chooses collectors, retries with backoff and records every fallback step.

| First result                          | Next step                                    |
|---------------------------------------|----------------------------------------------|
| ok                                    | done                                         |
| rate limited, 5xx                     | retry the same collector, after backoff      |
| no response                           | retry, then the next collector               |
| incomplete (empty, missing selector)  | next collector                               |
| blocked                               | stop: a refusal is never worked around       |
| skipped (robots, compliance)          | stop                                         |

Platform sources never reach a browser. They go to a platform collector or are
reported unavailable.
"""

import time
from collections.abc import Sequence
from typing import Protocol
from urllib.parse import urlsplit

from spyne_gtm.collectors.frontier import crawl_frontier
from spyne_gtm.collectors.page_base import FetchOptions, to_result
from spyne_gtm.collectors.playwright_collector import uses_stealth
from spyne_gtm.core.base import BaseCollector, CollectionResult
from spyne_gtm.core.compliance import ComplianceGuard, platform_for_host
from spyne_gtm.core.config import AppConfig
from spyne_gtm.core.log import get_logger
from spyne_gtm.core.models import (
    CollectOutcome,
    FallbackStep,
    FetchedPage,
    ScrapeJob,
    SourceType,
)
from spyne_gtm.core.ratelimit import CircuitBreaker, DomainRateLimiter

log = get_logger(__name__)


class WebFetcher(Protocol):
    """The part of a page collector the router needs."""

    @property
    def name(self) -> str: ...

    async def fetch_many(
        self, urls: Sequence[str], options: FetchOptions | None = None
    ) -> list[FetchedPage]: ...

    async def cached(self, url: str, options: FetchOptions | None = None) -> FetchedPage | None: ...

    async def close(self) -> None: ...


def _host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


class Router(BaseCollector):
    name = "router"

    def __init__(
        self,
        config: AppConfig,
        guard: ComplianceGuard,
        limiter: DomainRateLimiter,
        breaker: CircuitBreaker,
        primary: WebFetcher,
        fallback: WebFetcher | None = None,
        platform_collectors: Sequence[BaseCollector] = (),
    ) -> None:
        self._config = config
        self._guard = guard
        self._limiter = limiter
        self._breaker = breaker
        self._primary = primary
        self._fallback = fallback if config.settings.playwright.enabled else None
        self._platforms = list(platform_collectors)

    async def close(self) -> None:
        for collector in (self._primary, self._fallback, *self._platforms):
            if collector is not None:
                await collector.close()

    # -- web pages ------------------------------------------------------

    async def fetch_many(
        self, urls: Sequence[str], options: FetchOptions | None = None
    ) -> list[FetchedPage]:
        """Fetch web pages through the chain, returned in input order."""
        options = options or FetchOptions()
        pages: dict[str, FetchedPage] = {}
        chains: dict[tuple[WebFetcher, ...], list[str]] = {}
        for url in dict.fromkeys(urls):
            if platform := platform_for_host(_host(url)):
                pages[url] = self._platform_page(url, platform)
            else:
                chains.setdefault(self._chain(url), []).append(url)
        for chain, group in chains.items():
            pages.update(await self._run_chain(chain, group, options))
        return [pages[url] for url in urls]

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

    def _chain(self, url: str) -> tuple[WebFetcher, ...]:
        if self._fallback is None:
            return (self._primary,)
        if uses_stealth(self._config, url):
            # Opted-in domains go straight to the stealth browser, so a refusal from
            # the first pass is never followed by a disguised second attempt.
            return (self._fallback,)
        return (self._primary, self._fallback)

    def _platform_page(self, url: str, platform: SourceType) -> FetchedPage:
        decision = self._guard.check(platform, url)
        outcome = CollectOutcome.UNAVAILABLE if decision.allowed else CollectOutcome.SKIPPED
        reason = (
            f"{platform} URL: only a platform collector may read it"
            if decision.allowed
            else decision.reason
        )
        step = FallbackStep(collector=self.name, outcome=outcome, reason=reason)
        self._log_step(url, step)
        return FetchedPage(
            url=url,
            final_url=url,
            outcome=outcome,
            reason=reason,
            collector=self.name,
            fallback_trail=[step],
        )

    async def _run_chain(
        self, chain: tuple[WebFetcher, ...], urls: list[str], options: FetchOptions
    ) -> dict[str, FetchedPage]:
        attempts: dict[str, list[FetchedPage]] = {url: [] for url in urls}
        trails: dict[str, list[FallbackStep]] = {url: [] for url in urls}
        pending: list[str] = []
        for url in urls:
            for collector in chain:
                if hit := await collector.cached(url, options):
                    attempts[url].append(hit)
                    trails[url].append(
                        FallbackStep(collector=collector.name, outcome=hit.outcome, reason="cache")
                    )
                    break
            else:
                pending.append(url)

        for position, collector in enumerate(chain):
            if not pending:
                break
            await self._with_retries(collector, pending, options, attempts, trails)
            if position + 1 < len(chain):
                pending = [url for url in pending if self._falls_back(attempts[url][-1])]

        chosen: dict[str, FetchedPage] = {}
        for url, history in attempts.items():
            page = _best(history)
            page.fallback_trail = trails[url]
            chosen[url] = page
        return chosen

    async def _with_retries(
        self,
        collector: WebFetcher,
        urls: list[str],
        options: FetchOptions,
        attempts: dict[str, list[FetchedPage]],
        trails: dict[str, list[FallbackStep]],
    ) -> None:
        todo = list(urls)
        retries = 0
        while todo:
            started = time.monotonic()
            crashed = False
            try:
                pages = await collector.fetch_many(todo, options)
            except Exception as exc:  # a broken collector must not end the run
                crashed = True
                reason = f"collector failed: {type(exc).__name__}: {exc}"[:300]
                log.error("collector_failed", collector=collector.name, error=reason)
                pages = [
                    FetchedPage(
                        url=url,
                        final_url=url,
                        outcome=CollectOutcome.ERROR,
                        reason=reason,
                        collector=collector.name,
                    )
                    for url in todo
                ]
            # Pages in one batch run together, so each step carries the batch's time.
            duration = int((time.monotonic() - started) * 1000)
            again: list[str] = []
            for url, page in zip(todo, pages, strict=True):
                attempts[url].append(page)
                step = FallbackStep(
                    collector=collector.name,
                    outcome=page.outcome,
                    reason=page.reason,
                    duration_ms=duration,
                )
                trails[url].append(step)
                self._log_step(url, step)
                if not crashed and self._should_retry(url, page, retries):
                    again.append(url)
            todo = again
            retries += 1

    def _should_retry(self, url: str, page: FetchedPage, retries: int) -> bool:
        transient = page.outcome is CollectOutcome.RATE_LIMITED or (
            page.outcome is CollectOutcome.ERROR
            and (page.status_code is None or page.status_code >= 500)
        )
        if not transient:
            return False
        host = _host(url)
        policy = self._config.rate_limits.policy_for(host, SourceType.WEB)
        if retries >= policy.max_retries or self._breaker.refusal(host):
            return False
        return (page.retry_after_seconds or 0) <= policy.backoff_max_seconds

    def _falls_back(self, page: FetchedPage) -> bool:
        no_response = page.outcome is CollectOutcome.ERROR and page.status_code is None
        if not (no_response or page.outcome is CollectOutcome.INCOMPLETE):
            return False
        return self._breaker.refusal(_host(page.url)) is None

    def _log_step(self, url: str, step: FallbackStep) -> None:
        log.info(
            "route_step",
            url=url,
            collector=step.collector,
            outcome=step.outcome.value,
            reason=step.reason,
            duration_ms=step.duration_ms,
        )

    # -- jobs -----------------------------------------------------------

    def supports(self, job: ScrapeJob) -> bool:
        return True

    async def collect(self, job: ScrapeJob) -> CollectionResult:
        source = job.source_type
        if source is SourceType.WEB:
            source = platform_for_host(_host(job.target)) or source
        if source is not SourceType.WEB:
            return await self._collect_platform(job.model_copy(update={"source_type": source}))
        options = FetchOptions.from_job(job)
        if job.params.get("deep"):
            pages = await self.crawl_site(job.target, options)
        else:
            pages = await self.fetch_many([job.target], options)
        return to_result(pages, job)

    async def _collect_platform(self, job: ScrapeJob) -> CollectionResult:
        decision = self._guard.check(job.source_type, job.target)
        if not decision.allowed:
            return self._platform_result(job, CollectOutcome.SKIPPED, decision.reason)
        for collector in self._platforms:
            if not await self._can_take(collector, job):
                continue
            await self._limiter.acquire(job.source_type.value, job.source_type)
            started = time.monotonic()
            try:
                result = await collector.collect(job)
            except Exception as exc:  # platform channels are best effort
                reason = f"collector failed: {type(exc).__name__}: {exc}"[:300]
                result = CollectionResult(outcome=CollectOutcome.ERROR, reason=reason)
            step = FallbackStep(
                collector=collector.name,
                outcome=result.outcome,
                reason=result.reason,
                duration_ms=int((time.monotonic() - started) * 1000),
            )
            self._log_step(job.target, step)
            result.fallback_trail = [step, *result.fallback_trail]
            return result
        return self._platform_result(
            job,
            CollectOutcome.UNAVAILABLE,
            f"no collector is available for {job.source_type}",
        )

    async def _can_take(self, collector: BaseCollector, job: ScrapeJob) -> bool:
        try:
            return collector.supports(job) and await collector.is_healthy()
        except Exception as exc:
            log.error("health_check_failed", collector=collector.name, error=str(exc)[:300])
            return False

    def _platform_result(
        self, job: ScrapeJob, outcome: CollectOutcome, reason: str
    ) -> CollectionResult:
        step = FallbackStep(collector=self.name, outcome=outcome, reason=reason)
        self._log_step(job.target, step)
        return CollectionResult(outcome=outcome, reason=reason, fallback_trail=[step])


def _best(history: list[FetchedPage]) -> FetchedPage:
    """The last result, unless it failed and an earlier attempt returned partial content."""
    last = history[-1]
    if last.outcome in (CollectOutcome.ERROR, CollectOutcome.UNAVAILABLE):
        for page in history:
            if page.outcome is CollectOutcome.INCOMPLETE and page.html:
                return page
    return last
