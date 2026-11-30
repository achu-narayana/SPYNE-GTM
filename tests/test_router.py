"""Routing rules, with scripted collectors in place of browsers."""

from collections.abc import Sequence
from typing import Any

import pytest

from spyne_gtm.collectors.page_base import FetchOptions
from spyne_gtm.core.base import BaseCollector, CollectionResult
from spyne_gtm.core.compliance import ComplianceGuard
from spyne_gtm.core.config import AppConfig
from spyne_gtm.core.models import CollectOutcome, FetchedPage, ScrapeJob, SourceType
from spyne_gtm.core.ratelimit import CircuitBreaker, DomainRateLimiter
from spyne_gtm.core.router import Router

OK = CollectOutcome.OK
INCOMPLETE = CollectOutcome.INCOMPLETE
BLOCKED = CollectOutcome.BLOCKED
LIMITED = CollectOutcome.RATE_LIMITED
SKIPPED = CollectOutcome.SKIPPED
UNAVAILABLE = CollectOutcome.UNAVAILABLE
ERROR = CollectOutcome.ERROR
URL = "https://dealer.example/inventory"

Step = tuple[CollectOutcome, int | None] | tuple[CollectOutcome, int | None, float]


class Scripted:
    """Returns the next scripted result on each call; the last one repeats."""

    def __init__(self, name: str, *steps: Step | Exception, cache: bool = False) -> None:
        self.name = name
        self.steps = list(steps)
        self.cache = cache
        self.calls: list[list[str]] = []
        self.closed = False

    async def cached(self, url: str, options: FetchOptions | None = None) -> FetchedPage | None:
        return self._page(url, (OK, 200)) if self.cache else None

    async def fetch_many(
        self, urls: Sequence[str], options: FetchOptions | None = None
    ) -> list[FetchedPage]:
        self.calls.append(list(urls))
        step = self.steps[min(len(self.calls), len(self.steps)) - 1]
        if isinstance(step, Exception):
            raise step
        return [self._page(url, step) for url in urls]

    def _page(self, url: str, step: Step) -> FetchedPage:
        outcome, status = step[0], step[1]
        return FetchedPage(
            url=url,
            final_url=url,
            outcome=outcome,
            reason="" if outcome is OK else outcome.value,
            status_code=status,
            html="<p>partial</p>" if outcome in (OK, INCOMPLETE) else "",
            collector=self.name,
            retry_after_seconds=step[2] if len(step) > 2 else None,
        )

    async def close(self) -> None:
        self.closed = True


def router(
    config: AppConfig,
    primary: Scripted,
    fallback: Scripted | None = None,
    platforms: Sequence[BaseCollector] = (),
    *,
    allow_high_risk: bool = False,
) -> Router:
    limiter = DomainRateLimiter(config.rate_limits)
    return Router(
        config,
        ComplianceGuard(
            config.settings.compliance, config.sources, allow_high_risk=allow_high_risk
        ),
        limiter,
        CircuitBreaker(config.rate_limits, limiter),
        primary,
        fallback,
        platforms,
    )


async def route(subject: Router, url: str = URL) -> FetchedPage:
    (page,) = await subject.fetch_many([url])
    return page


def trail(page: FetchedPage) -> list[tuple[str, CollectOutcome]]:
    return [(step.collector, step.outcome) for step in page.fallback_trail]


async def test_success_needs_no_fallback(fast_config: AppConfig) -> None:
    first, second = Scripted("first", (OK, 200)), Scripted("second", (OK, 200))
    page = await route(router(fast_config, first, second))
    assert page.outcome is OK
    assert trail(page) == [("first", OK)]
    assert second.calls == []


async def test_incomplete_falls_back_once(fast_config: AppConfig) -> None:
    first, second = Scripted("first", (INCOMPLETE, 200)), Scripted("second", (OK, 200))
    page = await route(router(fast_config, first, second))
    assert (page.outcome, page.collector) == (OK, "second")
    assert trail(page) == [("first", INCOMPLETE), ("second", OK)]
    assert page.fallback_trail[0].reason == "incomplete"
    assert len(first.calls) == 1


@pytest.mark.parametrize(
    "step", [(BLOCKED, 403), (BLOCKED, 200), (SKIPPED, None), (UNAVAILABLE, None), (ERROR, 404)]
)
async def test_final_answers_are_not_worked_around(fast_config: AppConfig, step: Step) -> None:
    first, second = Scripted("first", step), Scripted("second", (OK, 200))
    page = await route(router(fast_config, first, second))
    assert page.outcome is step[0]
    assert len(first.calls) == 1
    assert second.calls == []


@pytest.mark.parametrize("step", [(LIMITED, 429), (ERROR, 503)])
async def test_transient_errors_retry_but_never_switch(fast_config: AppConfig, step: Step) -> None:
    first, second = Scripted("first", step), Scripted("second", (OK, 200))
    page = await route(router(fast_config, first, second))
    assert page.outcome is step[0]
    assert len(first.calls) == 1 + fast_config.rate_limits.default.max_retries
    assert second.calls == []


async def test_retry_can_succeed(fast_config: AppConfig) -> None:
    first = Scripted("first", (ERROR, 502), (OK, 200))
    page = await route(router(fast_config, first))
    assert page.outcome is OK
    assert trail(page) == [("first", ERROR), ("first", OK)]


async def test_long_retry_after_is_not_waited_for(fast_config: AppConfig) -> None:
    first = Scripted("first", (LIMITED, 429, 3600.0))
    page = await route(router(fast_config, first))
    assert (page.outcome, page.retry_after_seconds) == (LIMITED, 3600.0)
    assert len(first.calls) == 1


async def test_no_response_retries_then_falls_back(fast_config: AppConfig) -> None:
    fast_config.rate_limits.default.max_retries = 1
    first, second = Scripted("first", (ERROR, None)), Scripted("second", (OK, 200))
    page = await route(router(fast_config, first, second))
    assert page.outcome is OK
    assert trail(page) == [("first", ERROR), ("first", ERROR), ("second", OK)]


async def test_crashing_collector_falls_back_without_retry(fast_config: AppConfig) -> None:
    first = Scripted("first", RuntimeError("browser died"))
    second = Scripted("second", (OK, 200))
    page = await route(router(fast_config, first, second))
    assert page.outcome is OK
    assert len(first.calls) == 1
    assert "browser died" in page.fallback_trail[0].reason


async def test_partial_content_survives_a_failed_fallback(fast_config: AppConfig) -> None:
    first = Scripted("first", (INCOMPLETE, 200))
    second = Scripted("second", RuntimeError("no browser"))
    page = await route(router(fast_config, first, second))
    assert (page.outcome, page.collector, page.html) == (INCOMPLETE, "first", "<p>partial</p>")
    assert trail(page) == [("first", INCOMPLETE), ("second", ERROR)]


async def test_a_block_on_the_fallback_is_reported(fast_config: AppConfig) -> None:
    first, second = Scripted("first", (INCOMPLETE, 200)), Scripted("second", (BLOCKED, 403))
    page = await route(router(fast_config, first, second))
    assert page.outcome is BLOCKED


async def test_open_circuit_stops_retries_and_fallback(fast_config: AppConfig) -> None:
    first, second = Scripted("first", (ERROR, None)), Scripted("second", (OK, 200))
    subject = router(fast_config, first, second)
    for _ in range(fast_config.rate_limits.default.breaker_failure_threshold):
        subject._breaker.failure("dealer.example", SourceType.WEB, "down")
    page = await route(subject)
    assert page.outcome is ERROR
    assert len(first.calls) == 1
    assert second.calls == []


async def test_fallback_can_be_disabled(fast_config: AppConfig) -> None:
    fast_config.settings.playwright.enabled = False
    first, second = Scripted("first", (INCOMPLETE, 200)), Scripted("second", (OK, 200))
    page = await route(router(fast_config, first, second))
    assert page.outcome is INCOMPLETE
    assert second.calls == []


@pytest.mark.parametrize("url", ["https://owned.example/a", "https://www.owned.example/a"])
async def test_stealth_domains_go_straight_to_the_fallback(
    fast_config: AppConfig, url: str
) -> None:
    fast_config.settings.stealth.domains = ["Owned.example"]
    first, second = Scripted("first", (OK, 200)), Scripted("second", (BLOCKED, 403))
    page = await route(router(fast_config, first, second), url)
    assert trail(page) == [("second", BLOCKED)]
    assert first.calls == []


async def test_lookalike_domain_gets_no_stealth(fast_config: AppConfig) -> None:
    fast_config.settings.stealth.domains = ["owned.example"]
    first, second = Scripted("first", (OK, 200)), Scripted("second", (OK, 200))
    page = await route(router(fast_config, first, second), "https://notowned.example/")
    assert page.collector == "first"


async def test_cache_hit_from_either_collector(fast_config: AppConfig) -> None:
    first = Scripted("first", (INCOMPLETE, 200))
    second = Scripted("second", (OK, 200), cache=True)
    page = await route(router(fast_config, first, second))
    assert trail(page) == [("second", OK)]
    assert first.calls == second.calls == []


async def test_batch_keeps_order_and_separates_trails(fast_config: AppConfig) -> None:
    first = Scripted("first", (INCOMPLETE, 200))
    second = Scripted("second", (OK, 200))
    urls = ["https://b.example/", "https://a.example/", "https://b.example/"]
    pages = await router(fast_config, first, second).fetch_many(urls)
    assert [p.url for p in pages] == urls
    assert first.calls == [["https://b.example/", "https://a.example/"]]
    assert all(len(p.fallback_trail) == 2 for p in pages)


@pytest.mark.parametrize(
    ("url", "outcome"),
    [
        ("https://www.linkedin.com/company/x", SKIPPED),  # high risk, not allowed
        ("https://github.com/org/repo", UNAVAILABLE),
    ],
)
async def test_platform_urls_never_reach_a_browser(
    fast_config: AppConfig, url: str, outcome: CollectOutcome
) -> None:
    first = Scripted("first", (OK, 200))
    page = await route(router(fast_config, first), url)
    assert page.outcome is outcome
    assert first.calls == []


class Platform(BaseCollector):
    name = "platform"

    def __init__(self, *, healthy: bool = True, crash: bool = False) -> None:
        self.healthy = healthy
        self.crash = crash
        self.jobs: list[ScrapeJob] = []

    def supports(self, job: ScrapeJob) -> bool:
        return job.source_type in (SourceType.GITHUB, SourceType.LINKEDIN)

    async def is_healthy(self) -> bool:
        return self.healthy

    async def collect(self, job: ScrapeJob) -> CollectionResult:
        self.jobs.append(job)
        if self.crash:
            raise RuntimeError("channel broke")
        return CollectionResult(outcome=OK)


def job(target: str, source: SourceType = SourceType.WEB, **params: Any) -> ScrapeJob:
    return ScrapeJob(source_type=source, target=target, params=params)


async def test_platform_job_goes_to_its_collector(fast_config: AppConfig) -> None:
    platform = Platform()
    subject = router(fast_config, Scripted("first", (OK, 200)), platforms=[platform])
    result = await subject.collect(job("https://github.com/org/repo"))
    assert result.outcome is OK
    assert platform.jobs[0].source_type is SourceType.GITHUB
    assert [s.collector for s in result.fallback_trail] == ["platform"]


async def test_high_risk_job_needs_the_flag(fast_config: AppConfig) -> None:
    platform = Platform()
    web = Scripted("first", (OK, 200))
    linkedin = job("used car dealer", SourceType.LINKEDIN)
    refused = await router(fast_config, web, platforms=[platform]).collect(linkedin)
    assert refused.outcome is SKIPPED
    assert platform.jobs == []
    allowed = router(fast_config, web, platforms=[platform], allow_high_risk=True)
    assert (await allowed.collect(linkedin)).outcome is OK


@pytest.mark.parametrize(
    ("platform", "outcome"),
    [(None, UNAVAILABLE), (Platform(healthy=False), UNAVAILABLE), (Platform(crash=True), ERROR)],
)
async def test_platform_failures_degrade(
    fast_config: AppConfig, platform: Platform | None, outcome: CollectOutcome
) -> None:
    web = Scripted("first", (OK, 200))
    subject = router(fast_config, web, platforms=[platform] if platform else [])
    result = await subject.collect(job("https://github.com/org/repo"))
    assert result.outcome is outcome
    assert result.fallback_trail
    assert web.calls == []


async def test_failing_health_check_means_unavailable(fast_config: AppConfig) -> None:
    class Sick(Platform):
        async def is_healthy(self) -> bool:
            raise RuntimeError("no such command")

    subject = router(fast_config, Scripted("first", (OK, 200)), platforms=[Sick()])
    result = await subject.collect(job("https://github.com/org/repo"))
    assert result.outcome is UNAVAILABLE


async def test_malformed_url_does_not_raise(fast_config: AppConfig) -> None:
    first = Scripted("first", (SKIPPED, None))
    page = await route(router(fast_config, first, Scripted("second", (OK, 200))), "http://[bad")
    assert page.outcome is SKIPPED


async def test_web_job_returns_documents_with_the_trail(fast_config: AppConfig) -> None:
    first, second = Scripted("first", (INCOMPLETE, 200)), Scripted("second", (OK, 200))
    subject = router(fast_config, first, second)
    result = await subject.collect(job(URL))
    (document,) = result.documents
    assert document.collector_used == "second"
    assert [s.collector for s in document.fallback_trail] == ["first", "second"]
    await subject.close()
    assert first.closed
    assert second.closed
