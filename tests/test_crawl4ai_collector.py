"""Real Chromium against a local server. No external network is used."""

import asyncio
from collections.abc import AsyncIterator, Iterator
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from browser import BROWSER_ARGS, local_gate
from dealer_site import Site, serve_site
from spyne_gtm.collectors.crawl4ai_collector import Crawl4AICollector, _Batch, _PacedLimiter
from spyne_gtm.collectors.page_base import FetchOptions
from spyne_gtm.core.cache import ContentCache
from spyne_gtm.core.compliance import ComplianceGuard
from spyne_gtm.core.config import AppConfig
from spyne_gtm.core.models import CollectOutcome, FetchedPage, ScrapeJob, SourceType
from spyne_gtm.core.ratelimit import CircuitBreaker, DomainRateLimiter
from spyne_gtm.core.storage import Database, Storage
from spyne_gtm.extractors.contact_extractor import extract_contacts
from spyne_gtm.extractors.pages import PageType, classify_url
from spyne_gtm.extractors.tech_stack import detect_tech
from spyne_gtm.extractors.vehicle_page import (
    aggregate_photo_audit,
    analyze_vdp,
    estimate_inventory,
)

pytestmark = [
    pytest.mark.browser,
    # Crawl4AI opens SQLite connections it never closes (its robots and cache stores),
    # which Python 3.13 reports when they are garbage collected.
    pytest.mark.filterwarnings("ignore::pytest.PytestUnraisableExceptionWarning"),
    pytest.mark.filterwarnings("ignore:unclosed database:ResourceWarning"),
]


@pytest.fixture
def site() -> Iterator[Site]:
    with serve_site() as running:
        yield running


@pytest.fixture
async def collector(fast_config: AppConfig, database: Database) -> AsyncIterator[Crawl4AICollector]:
    limiter = DomainRateLimiter(fast_config.rate_limits)
    async with Crawl4AICollector(
        fast_config,
        local_gate(fast_config),
        limiter,
        CircuitBreaker(fast_config.rate_limits, limiter),
        ContentCache(database),
        browser_args=BROWSER_ARGS,
    ) as instance:
        yield instance


async def _one(
    collector: Crawl4AICollector, url: str, options: FetchOptions | None = None
) -> FetchedPage:
    (page,) = await collector.fetch_many([url], options)
    return page


async def test_scroll_load_more_network_and_consent(
    collector: Crawl4AICollector, site: Site, fast_config: AppConfig
) -> None:
    page = await _one(collector, f"{site.base}/inventory", FetchOptions(wait_for="css:.card"))
    assert page.outcome is CollectOutcome.OK, page.reason
    assert page.html.count('class="card"') == 28  # 20 by scrolling, 8 by button
    assert "/submitted" not in " ".join(site.paths())
    estimate = estimate_inventory(page)
    assert estimate is not None
    assert (estimate.count, estimate.method) == (48, "network_json")
    assert fast_config.settings.user_agent in site.agents
    home = await _one(collector, f"{site.base}/")
    assert "onetrust-banner" not in home.html
    assert "<title>rejected</title>" in home.html


async def test_private_subresources_are_aborted(collector: Crawl4AICollector, site: Site) -> None:
    page = await _one(collector, f"{site.base}/used/2021-honda-civic-0")
    assert page.outcome is CollectOutcome.OK, page.reason
    assert "/secret.png" not in site.paths()
    photos = analyze_vdp(page)
    assert len(photos.photo_urls) == 3
    assert (800, 600) in photos.dimensions


async def test_refusals_never_reach_the_server(collector: Crawl4AICollector, site: Site) -> None:
    urls = [
        f"{site.base}/private/admin",
        f"http://127.0.0.1:{site.port}/",
        "https://www.linkedin.com/company/x",
    ]
    pages = await collector.fetch_many(urls)
    assert [p.url for p in pages] == urls
    assert {p.outcome for p in pages} == {CollectOutcome.SKIPPED}
    assert [p for p in site.paths() if p != "/robots.txt"] == []


async def test_redirect_to_disallowed_page_is_discarded(
    collector: Crawl4AICollector, site: Site
) -> None:
    page = await _one(collector, f"{site.base}/to-private")
    assert page.outcome is CollectOutcome.SKIPPED, page.reason
    assert page.html == ""
    assert "redirected" in page.reason


async def test_outcomes(collector: Crawl4AICollector, site: Site) -> None:
    pages = await collector.fetch_many([f"{site.base}/missing", f"{site.base}/forbidden"])
    detail = [(p.url, p.status_code, p.reason, p.html[:200]) for p in pages]
    assert [p.outcome for p in pages] == [CollectOutcome.ERROR, CollectOutcome.BLOCKED], detail
    small = await _one(
        collector, f"{site.base}/small", FetchOptions(expected_selectors=("#absent",))
    )
    assert small.outcome is CollectOutcome.INCOMPLETE


async def test_unmet_wait_condition(
    collector: Crawl4AICollector, site: Site, fast_config: AppConfig
) -> None:
    fast_config.settings.crawl.page_timeout_ms = 3000
    page = await _one(collector, f"{site.base}/about-us", FetchOptions(wait_for="css:.never"))
    assert page.outcome is CollectOutcome.INCOMPLETE, page.reason


async def test_repeated_rate_limits_open_the_circuit(
    collector: Crawl4AICollector, site: Site, fast_config: AppConfig
) -> None:
    fast_config.settings.crawl.concurrency = 1
    fast_config.rate_limits.default.breaker_failure_threshold = 2
    pages = await collector.fetch_many([f"{site.base}/limited/{i}" for i in range(4)])
    assert [p.outcome for p in pages].count(CollectOutcome.RATE_LIMITED) == 2
    assert [p.outcome for p in pages].count(CollectOutcome.UNAVAILABLE) == 2
    assert sum(p.startswith("/limited") for p in site.paths()) == 2
    refused = next(p for p in pages if p.outcome is CollectOutcome.UNAVAILABLE)
    assert "circuit open" in refused.reason
    assert refused.retry_after_seconds


async def test_repeated_refusals_stop_requests(
    collector: Crawl4AICollector, site: Site, fast_config: AppConfig
) -> None:
    fast_config.settings.crawl.concurrency = 1
    pages = await collector.fetch_many([f"{site.base}/forbidden/{i}" for i in range(4)])
    assert {p.outcome for p in pages} == {CollectOutcome.BLOCKED}
    assert sum(p.startswith("/forbidden") for p in site.paths()) == 2


async def test_cache_avoids_second_request(collector: Crawl4AICollector, site: Site) -> None:
    first = await _one(collector, f"{site.base}/about-us")
    second = await _one(collector, f"{site.base}/about-us?utm_source=x")
    assert not first.from_cache
    assert second.from_cache
    assert second.html == first.html
    assert site.paths().count("/about-us") == 1


async def test_session_reuses_one_tab(collector: Crawl4AICollector, site: Site) -> None:
    pages = await collector.fetch_many([f"{site.base}/a", f"{site.base}/b"], session_id="flow-1")
    assert [p.outcome for p in pages] == [CollectOutcome.OK] * 2


async def test_crawl_finds_key_pages_within_limits(
    collector: Crawl4AICollector, site: Site, fast_config: AppConfig, storage: Storage
) -> None:
    fast_config.settings.crawl.vdp_sample_size = 2
    pages = await collector.crawl_site(f"{site.base}/", max_depth=2, max_pages=12)
    by_path = {urlsplit(p.url).path: p for p in pages}
    assert len(pages) <= 12
    assert {"/", "/inventory", "/about-us", "/meet-our-staff", "/careers"} <= set(by_path)
    assert by_path["/private/admin"].outcome is CollectOutcome.SKIPPED
    assert "/private/admin" not in site.paths()
    assert "/brochure.pdf" not in site.paths()
    assert all(urlsplit(p.url).hostname == "dealer.test" for p in pages)
    vdps = [p for p in pages if classify_url(p.final_url) is PageType.VDP]
    assert len(vdps) == 2
    assert all(p.depth == 2 for p in vdps)

    # The extractors turn the crawl into a stored company record.
    from spyne_gtm.core.models import Company

    guard = ComplianceGuard(fast_config.settings.compliance, fast_config.sources)
    home = extract_contacts(by_path["/"], "dealer.test", guard)
    audit = aggregate_photo_audit([analyze_vdp(p) for p in vdps])
    inventory = estimate_inventory(by_path["/inventory"])
    assert inventory is not None
    saved = await storage.save_company(
        Company(
            name=home.name or "unknown",
            domain="dealer.test",
            phone=home.phone,
            emails=home.emails,
            socials=home.socials,
            locations=home.locations,
            tech_stack=detect_tech(by_path["/"], fast_config.fingerprints.fingerprints),
            inventory_count=inventory.count,
            photo_audit=audit,
            sources=[p.provenance for p in (by_path["/"], by_path["/inventory"], *vdps)],
            confidence=0.7,
        )
    )
    assert saved.inventory_count == 48
    assert saved.photo_audit is not None
    assert saved.photo_audit.vdps_sampled == 2
    assert saved.photo_audit.has_360


async def test_page_budget_counts_failures(collector: Crawl4AICollector, site: Site) -> None:
    pages = await collector.crawl_site(f"{site.base}/", max_pages=3)
    assert len(pages) == 3


@pytest.mark.parametrize("target", ["not a url", "http://127.0.0.1/", "ftp://dealer.test/x"])
async def test_bad_crawl_target_is_skipped(collector: Crawl4AICollector, target: str) -> None:
    pages = await collector.crawl_site(target)
    assert [p.outcome for p in pages] == [CollectOutcome.SKIPPED]


async def test_collect_returns_documents(collector: Crawl4AICollector, site: Site) -> None:
    job = ScrapeJob(source_type=SourceType.WEB, target=f"{site.base}/about-us")
    assert collector.supports(job)
    result = await collector.collect(job)
    assert result.outcome is CollectOutcome.OK
    (document,) = result.documents
    assert document.job_id == job.id
    assert document.collector_used == "crawl4ai"
    assert "dealership" in document.content_markdown


@pytest.mark.parametrize(
    ("observed", "headers", "expected", "status"),
    [
        (403, {}, CollectOutcome.BLOCKED, 403),  # the intermittent case seen in testing
        (200, {}, CollectOutcome.OK, 200),
        (None, {}, CollectOutcome.ERROR, None),  # an invented 200 is not trusted
        (None, {"server": "x"}, CollectOutcome.OK, 200),
    ],
)
async def test_status_comes_from_the_browser(
    collector: Crawl4AICollector,
    observed: int | None,
    headers: dict[str, str],
    expected: CollectOutcome,
    status: int | None,
) -> None:
    url = "http://dealer.test/page"
    if observed is not None:
        collector._statuses[url] = observed
    reported = SimpleNamespace(
        url=url,
        status_code=200,
        redirected_url=url,
        response_headers=headers,
        html="<p>" + "forbidden or not, this is visible text. " * 3 + "</p>",
    )
    page = await collector._to_page(url, reported, FetchOptions(), _Batch({}))
    assert (page.outcome, page.status_code) == (expected, status)


def test_refusal_hidden_behind_200_still_reaches_the_breaker(
    collector: Crawl4AICollector,
) -> None:
    url = "http://dealer.test/a"
    collector._statuses[url] = 429
    collector._retry_after[url] = "3600"
    batch = _Batch({})
    _PacedLimiter(collector, batch).update_delay(url, 200)
    refusal = collector._breaker.refusal("dealer.test")
    assert refusal is not None
    assert refusal.retry_after_seconds > 3500
    assert url in batch.reported


async def test_concurrent_pages_wait_for_the_request_guard(
    collector: Crawl4AICollector,
) -> None:
    installed = asyncio.Event()

    class SlowContext:
        calls = 0

        def on(self, *_args: object) -> None:
            pass

        async def route(self, *_args: object) -> None:
            self.calls += 1
            await installed.wait()

    context = SlowContext()
    first, second = (
        asyncio.ensure_future(collector._guard_page(object(), context=context)) for _ in range(2)
    )
    await asyncio.sleep(0.05)
    assert not first.done()
    assert not second.done()
    installed.set()
    await asyncio.gather(first, second)
    assert context.calls == 1
