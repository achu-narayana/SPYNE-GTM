"""Both real browsers behind the router, against the local site."""

from collections.abc import AsyncIterator, Iterator

import pytest
from bs4 import BeautifulSoup
from pydantic import SecretStr

from browser import BROWSER_ARGS, local_gate
from dealer_site import Site, serve_site
from spyne_gtm.collectors.crawl4ai_collector import Crawl4AICollector
from spyne_gtm.collectors.page_base import FetchOptions
from spyne_gtm.collectors.playwright_collector import PlaywrightCollector, _proxy
from spyne_gtm.core.cache import ContentCache
from spyne_gtm.core.compliance import ComplianceGuard
from spyne_gtm.core.config import AppConfig
from spyne_gtm.core.models import CollectOutcome, FetchedPage
from spyne_gtm.core.ratelimit import CircuitBreaker, DomainRateLimiter
from spyne_gtm.core.router import Router
from spyne_gtm.core.storage import Database
from spyne_gtm.extractors.vehicle_page import estimate_inventory

pytestmark = [
    pytest.mark.browser,
    pytest.mark.filterwarnings("ignore::pytest.PytestUnraisableExceptionWarning"),
    pytest.mark.filterwarnings("ignore:unclosed database:ResourceWarning"),
]
LATE = FetchOptions(expected_selectors=("#late",))


@pytest.fixture
def site() -> Iterator[Site]:
    with serve_site() as running:
        yield running


@pytest.fixture
async def router(fast_config: AppConfig, database: Database) -> AsyncIterator[Router]:
    gate = local_gate(fast_config)
    limiter = DomainRateLimiter(fast_config.rate_limits)
    breaker = CircuitBreaker(fast_config.rate_limits, limiter)
    cache = ContentCache(database)
    shared = (fast_config, gate, limiter, breaker, cache)
    async with Router(
        fast_config,
        ComplianceGuard(fast_config.settings.compliance, fast_config.sources),
        limiter,
        breaker,
        Crawl4AICollector(*shared, browser_args=BROWSER_ARGS),
        PlaywrightCollector(*shared, browser_args=BROWSER_ARGS),
    ) as instance:
        yield instance


async def _one(router: Router, url: str, options: FetchOptions | None = None) -> FetchedPage:
    (page,) = await router.fetch_many([url], options)
    return page


def _steps(page: FetchedPage) -> list[tuple[str, str]]:
    return [(step.collector, step.outcome.value) for step in page.fallback_trail]


def _hits(site: Site, path: str) -> int:
    return sum(p.startswith(path) for p in site.paths())


async def test_fallback_recovers_content_behind_a_wheel_event(
    router: Router, site: Site, fast_config: AppConfig
) -> None:
    page = await _one(router, f"{site.base}/wheel", LATE)
    assert _steps(page) == [("crawl4ai", "incomplete"), ("playwright", "ok")], page.reason
    assert "missing selectors: #late" in page.fallback_trail[0].reason
    assert 'id="late"' in page.html
    assert "late content" in page.markdown
    assert any(link.url == f"{site.base}/about-us" for link in page.links)
    (api,) = [r for r in page.network if r.url.endswith("/api/inventory")]
    assert api.body == '{"results": {"totalCount": 48}}'
    assert site.agents == {fast_config.settings.user_agent}

    cached = await _one(router, f"{site.base}/wheel", LATE)
    assert cached.from_cache
    assert _hits(site, "/wheel") == 2


async def test_incomplete_on_both_stays_incomplete(router: Router, site: Site) -> None:
    page = await _one(router, f"{site.base}/small", FetchOptions(expected_selectors=("#absent",)))
    assert page.outcome is CollectOutcome.INCOMPLETE
    assert _steps(page) == [("crawl4ai", "incomplete"), ("playwright", "incomplete")]


async def test_blocked_is_requested_once(router: Router, site: Site) -> None:
    page = await _one(router, f"{site.base}/forbidden")
    assert (page.outcome, page.status_code) == (CollectOutcome.BLOCKED, 403)
    assert _steps(page) == [("crawl4ai", "blocked")]
    assert _hits(site, "/forbidden") == 1


async def test_server_error_is_retried_until_it_recovers(router: Router, site: Site) -> None:
    page = await _one(router, f"{site.base}/flaky")
    assert page.outcome is CollectOutcome.OK, page.reason
    assert _steps(page) == [("crawl4ai", "error"), ("crawl4ai", "error"), ("crawl4ai", "ok")]
    assert _hits(site, "/flaky") == 3


async def test_rate_limit_retries_are_bounded(
    router: Router, site: Site, fast_config: AppConfig
) -> None:
    page = await _one(router, f"{site.base}/limited/x")
    attempts = 1 + fast_config.rate_limits.default.max_retries
    assert page.outcome is CollectOutcome.RATE_LIMITED
    assert _hits(site, "/limited") == attempts
    assert {step.collector for step in page.fallback_trail} == {"crawl4ai"}


async def test_long_retry_after_stops_the_host(router: Router, site: Site) -> None:
    page = await _one(router, f"{site.base}/come-back-later")
    assert page.outcome is CollectOutcome.RATE_LIMITED
    assert page.retry_after_seconds == 3600
    after = await _one(router, f"{site.base}/about-us")
    assert after.outcome is CollectOutcome.UNAVAILABLE, after.reason
    assert _hits(site, "/come-back-later") == 1
    assert _hits(site, "/about-us") == 0


async def test_playwright_refusals_and_guard(router: Router, site: Site) -> None:
    fallback = router._fallback
    assert isinstance(fallback, PlaywrightCollector)
    refused = await fallback.fetch_many([f"{site.base}/private/admin"])
    assert refused[0].outcome is CollectOutcome.SKIPPED
    redirected, vdp, missing = await fallback.fetch_many(
        [
            f"{site.base}/to-private",
            f"{site.base}/used/2021-honda-civic-0",
            f"{site.base}/missing",
        ]
    )
    assert redirected.outcome is CollectOutcome.SKIPPED, redirected.reason
    assert redirected.html == ""
    assert vdp.outcome is CollectOutcome.OK, vdp.reason
    assert "/secret.png" not in site.paths()
    assert "data-gtm-w" in vdp.html
    assert (missing.outcome, missing.status_code) == (CollectOutcome.ERROR, 404)


async def test_playwright_scrolls_clicks_and_respects_waits(
    router: Router, site: Site, fast_config: AppConfig
) -> None:
    fallback = router._fallback
    assert isinstance(fallback, PlaywrightCollector)
    (page,) = await fallback.fetch_many([f"{site.base}/inventory"])
    assert page.outcome is CollectOutcome.OK, page.reason
    assert page.html.count('class="card"') == 28
    assert "/submitted" not in " ".join(site.paths())
    estimate = estimate_inventory(page)
    assert estimate is not None
    assert (estimate.count, estimate.method) == (48, "network_json")
    fast_config.settings.crawl.page_timeout_ms = 3000
    (waiting,) = await fallback.fetch_many(
        [f"{site.base}/about-us"], FetchOptions(wait_for="css:.never")
    )
    assert waiting.outcome is CollectOutcome.INCOMPLETE, waiting.reason


@pytest.mark.parametrize(("domains", "webdriver"), [([], "true"), (["dealer.test"], "false")])
async def test_stealth_is_opt_in_and_keeps_the_declared_agent(
    router: Router, site: Site, fast_config: AppConfig, domains: list[str], webdriver: str
) -> None:
    fast_config.settings.stealth.domains = domains
    fallback = router._fallback
    assert isinstance(fallback, PlaywrightCollector)
    (page,) = await fallback.fetch_many([f"{site.base}/fingerprint"])
    assert page.outcome is CollectOutcome.OK, page.reason
    soup = BeautifulSoup(page.html, "lxml")
    seen = {key: soup.select_one(f"#{key}") for key in ("agent", "driver")}
    assert seen["driver"] is not None
    assert seen["driver"].text == webdriver
    assert seen["agent"] is not None
    assert seen["agent"].text == fast_config.settings.user_agent
    assert site.agents == {fast_config.settings.user_agent}


async def test_stealth_domain_is_routed_to_playwright(
    router: Router, site: Site, fast_config: AppConfig
) -> None:
    fast_config.settings.stealth.domains = ["dealer.test"]
    page = await _one(router, f"{site.base}/about-us")
    assert _steps(page) == [("playwright", "ok")], page.reason


async def test_unreachable_server_is_deferred(router: Router) -> None:
    # Nothing listens on port 1, so robots.txt cannot be read.
    page = await _one(router, "http://dealer.test:1/")
    assert page.outcome is CollectOutcome.UNAVAILABLE, page.reason
    assert _steps(page) == [("crawl4ai", "unavailable")]


async def test_dropped_connections_fall_back_and_end_as_errors(
    router: Router, site: Site, fast_config: AppConfig
) -> None:
    fast_config.rate_limits.default.max_retries = 1
    page = await _one(router, f"{site.base}/drop")
    assert (page.outcome, page.status_code) == (CollectOutcome.ERROR, None), page.reason
    assert _steps(page) == [("crawl4ai", "error")] * 2 + [("playwright", "error")] * 2


async def test_routed_crawl(router: Router, site: Site) -> None:
    pages = await router.crawl_site(f"{site.base}/", max_depth=1, max_pages=5)
    assert len(pages) == 5
    assert all(page.fallback_trail for page in pages)
    assert "/private/admin" not in site.paths()


def test_proxy_credentials_are_split_from_the_server(config: AppConfig) -> None:
    assert _proxy(config) is None
    config.settings.proxy.enabled = True
    config.secrets.proxy_url = SecretStr("http://us%40er:p%3Aw@proxy.example:8080")
    assert _proxy(config) == {
        "server": "http://proxy.example:8080",
        "username": "us@er",
        "password": "p:w",
    }
    config.secrets.proxy_url = SecretStr("proxy.example:8080")
    with pytest.raises(ValueError, match="GTM_PROXY_URL"):
        _proxy(config)
