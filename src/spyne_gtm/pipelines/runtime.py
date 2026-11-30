"""Builds every component from the configuration, and closes them again."""

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Protocol

from spyne_gtm.collectors.agent_reach_client import AgentReachClient
from spyne_gtm.collectors.agent_reach_collector import AgentReachCollector
from spyne_gtm.collectors.crawl4ai_collector import Crawl4AICollector
from spyne_gtm.collectors.gate import FetchGate
from spyne_gtm.collectors.page_base import FetchOptions
from spyne_gtm.collectors.playwright_collector import PlaywrightCollector
from spyne_gtm.core.base import CollectionResult
from spyne_gtm.core.cache import ContentCache
from spyne_gtm.core.compliance import ComplianceGuard, StaticDoNotContact
from spyne_gtm.core.config import AppConfig
from spyne_gtm.core.log import get_logger
from spyne_gtm.core.models import CollectOutcome, FetchedPage, JobStatus, ScrapeJob
from spyne_gtm.core.netguard import NetworkPolicy, Resolver
from spyne_gtm.core.ratelimit import CircuitBreaker, DomainRateLimiter
from spyne_gtm.core.robots import RobotsFetcher, RobotsGate
from spyne_gtm.core.router import Router
from spyne_gtm.core.storage import Database, Storage
from spyne_gtm.extractors.llm_extractor import LLMExtractor

log = get_logger(__name__)


class Collection(Protocol):
    """What pipelines need from the router."""

    async def fetch_many(
        self, urls: Sequence[str], options: FetchOptions | None = None
    ) -> list[FetchedPage]: ...

    async def crawl_site(
        self,
        start_url: str,
        options: FetchOptions | None = None,
        *,
        max_depth: int | None = None,
        max_pages: int | None = None,
    ) -> list[FetchedPage]: ...

    async def collect(self, job: ScrapeJob) -> CollectionResult: ...


@dataclass
class Services:
    config: AppConfig
    guard: ComplianceGuard
    storage: Storage
    router: Collection
    llm: LLMExtractor | None = None
    reach: AgentReachCollector | None = None


@dataclass(frozen=True)
class Overrides:
    """Replacements for the network-facing parts, used by tests and the local demo."""

    resolver: Resolver | None = None
    robots_fetcher: RobotsFetcher | None = None
    browser_args: Sequence[str] = ()
    reach_client: AgentReachClient | None = None


def job_status(outcome: CollectOutcome) -> JobStatus:
    """Failed jobs are retried by a resumed run; the others are final."""
    if outcome in (CollectOutcome.OK, CollectOutcome.INCOMPLETE):
        return JobStatus.SUCCEEDED
    if outcome is CollectOutcome.BLOCKED:
        return JobStatus.BLOCKED
    if outcome is CollectOutcome.SKIPPED:
        return JobStatus.SKIPPED
    return JobStatus.FAILED


@asynccontextmanager
async def build_services(
    config: AppConfig, *, allow_high_risk: bool = False, overrides: Overrides | None = None
) -> AsyncIterator[Services]:
    overrides = overrides or Overrides()
    dnc_file = config.settings.compliance.do_not_contact_file
    guard = ComplianceGuard(
        config.settings.compliance,
        config.sources,
        allow_high_risk=allow_high_risk,
        do_not_contact=None if dnc_file is None else StaticDoNotContact.from_file(dnc_file),
    )
    async with Database(config.settings.database_url) as database:
        storage = Storage(database, guard)
        if config.settings.retention_days.purge_on_start:
            purged = await storage.purge_expired(config.settings.retention_days)
            if any(purged.values()):
                log.info("retention_purge", **purged)
        cache = ContentCache(database)
        network = NetworkPolicy(overrides.resolver) if overrides.resolver else NetworkPolicy()
        if overrides.robots_fetcher:
            robots = RobotsGate(
                config.settings.user_agent, network, fetcher=overrides.robots_fetcher
            )
        else:
            robots = RobotsGate(config.settings.user_agent, network)
        limiter = DomainRateLimiter(config.rate_limits)
        breaker = CircuitBreaker(config.rate_limits, limiter)
        gate = FetchGate(guard, config.sources, network, robots)
        browsers = (config, gate, limiter, breaker, cache)
        reach = AgentReachCollector(config, guard, limiter, robots, cache, overrides.reach_client)
        async with Router(
            config,
            guard,
            limiter,
            breaker,
            Crawl4AICollector(*browsers, browser_args=overrides.browser_args),
            PlaywrightCollector(*browsers, browser_args=overrides.browser_args),
            [reach],
        ) as router:
            llm = LLMExtractor(
                config.settings.llm,
                config.secrets.anthropic_api_key,
                cache,
                cache_ttl_seconds=config.settings.cache.llm_ttl_seconds,
            )
            yield Services(config, guard, storage, router, llm, reach)
