"""Pipelines over recorded fixture pages, with a stand-in for the router. No browser."""

import csv
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from dealer_site import fixture_page
from spyne_gtm.collectors.page_base import FetchOptions
from spyne_gtm.core.base import CollectionResult
from spyne_gtm.core.compliance import ComplianceGuard, StaticDoNotContact
from spyne_gtm.core.config import AppConfig
from spyne_gtm.core.models import (
    CollectOutcome,
    Company,
    FetchedPage,
    JobStatus,
    PageLink,
    Provenance,
    RawDocument,
    ScrapeJob,
    SourceType,
)
from spyne_gtm.core.storage import Database, RecordKind, Storage
from spyne_gtm.extractors.llm_extractor import (
    DealerPageData,
    LLMOutcome,
    LLMStatus,
    TeamMember,
)
from spyne_gtm.pipelines.batch import InputError, build_jobs, read_rows, run_batch
from spyne_gtm.pipelines.contact_discovery import discover_contacts
from spyne_gtm.pipelines.dealer_discovery import discover, icp_queries
from spyne_gtm.pipelines.dealer_site_audit import audit_site
from spyne_gtm.pipelines.runtime import Services
from spyne_gtm.pipelines.signal_monitor import monitor_signals

BASE = "https://dealer.example"
OK = CollectOutcome.OK


def site_pages() -> list[FetchedPage]:
    return [
        fixture_page("index.html", f"{BASE}/"),
        fixture_page("inventory.html", f"{BASE}/inventory"),
        fixture_page("staff.html", f"{BASE}/meet-our-staff"),
        fixture_page("vdp_full.html", f"{BASE}/used/2021-honda-civic-0"),
        fixture_page("vdp_empty.html", f"{BASE}/used/2021-honda-civic-1"),
    ]


class Fake:
    def __init__(
        self,
        pages: Sequence[FetchedPage] = (),
        results: Sequence[CollectionResult] = (),
    ) -> None:
        self.pages = list(pages)
        self.results = list(results)
        self.jobs: list[ScrapeJob] = []
        self.crawls: list[str] = []

    async def crawl_site(
        self,
        start_url: str,
        options: FetchOptions | None = None,
        *,
        max_depth: int | None = None,
        max_pages: int | None = None,
    ) -> list[FetchedPage]:
        self.crawls.append(start_url)
        return [page.model_copy(deep=True) for page in self.pages]

    async def fetch_many(
        self, urls: Sequence[str], options: FetchOptions | None = None
    ) -> list[FetchedPage]:
        known = {page.url: page for page in self.pages}
        return [known[url] for url in urls]

    async def collect(self, job: ScrapeJob) -> CollectionResult:
        self.jobs.append(job)
        return self.results[min(len(self.jobs), len(self.results)) - 1]


@pytest.fixture
async def services(config: AppConfig, database: Database) -> Services:
    guard = ComplianceGuard(config.settings.compliance, config.sources)
    return Services(config, guard, Storage(database, guard), Fake(site_pages()))


def document(url: str, title: str = "", text: str = "x", **extra: Any) -> RawDocument:
    return RawDocument(
        url=url,
        source=extra.pop("source", SourceType.SEARCH),
        title=title,
        content_markdown=text,
        html_hash=url,
        collector_used="agent_reach:exa",
        confidence=0.6,
        **extra,
    )


# -- audit ---------------------------------------------------------------------


async def test_audit_builds_and_stores_a_company(services: Services) -> None:
    result = await audit_site(services, "dealer.example")
    assert result.status is JobStatus.SUCCEEDED, result.reason
    company = result.company
    assert company is not None
    assert company.domain == "dealer.example"
    assert company.name
    assert company.emails
    assert all(services.guard.is_generic_email(e) for e in company.emails)
    assert company.photo_audit is not None
    assert company.photo_audit.vdps_sampled == 2
    assert company.photo_audit.has_360
    assert company.inventory_urls == [f"{BASE}/inventory"]
    assert company.team_page_url == f"{BASE}/meet-our-staff"
    assert len(company.sources) == 5
    assert await services.storage.get_company("dealer.example") == company
    stored = await services.storage.list_contacts("dealer.example")
    assert {c.name for c in stored} == {p.name for p in result.contacts}
    assert await services.storage.get_documents(f"{BASE}/inventory")


async def test_audit_without_saving_stores_nothing(services: Services) -> None:
    result = await audit_site(services, BASE, save=False)
    assert result.company is not None
    assert await services.storage.get_company("dealer.example") is None


@pytest.mark.parametrize(
    ("outcome", "status"),
    [
        (CollectOutcome.BLOCKED, JobStatus.BLOCKED),
        (CollectOutcome.SKIPPED, JobStatus.SKIPPED),
        (CollectOutcome.UNAVAILABLE, JobStatus.FAILED),
        (CollectOutcome.ERROR, JobStatus.FAILED),
        (CollectOutcome.INCOMPLETE, JobStatus.FAILED),  # and it has no content
    ],
)
async def test_unreadable_home_page_gives_no_company(
    services: Services, outcome: CollectOutcome, status: JobStatus
) -> None:
    page = FetchedPage(
        url=f"{BASE}/", final_url=f"{BASE}/", outcome=outcome, reason="why", collector="t"
    )
    services.router = Fake([page])
    result = await audit_site(services, BASE)
    assert (result.status, result.company, result.reason) == (status, None, "why")


async def test_audit_without_vehicle_pages_leaves_the_photo_audit_unknown(
    services: Services,
) -> None:
    services.router = Fake(site_pages()[:1])
    result = await audit_site(services, BASE)
    assert result.company is not None
    assert result.company.photo_audit is None
    assert result.company.inventory_count is None
    assert any("photo audit is unknown" in note for note in result.notes)


class StubLLM:
    def __init__(self, outcome: LLMOutcome[DealerPageData]) -> None:
        self.outcome = outcome
        self.calls: list[str] = []

    async def extract(self, _content: str, _model: object, _instruction: str, *, url: str) -> Any:
        self.calls.append(url)
        return self.outcome


async def test_llm_fills_only_gaps_and_is_filtered(services: Services) -> None:
    bare = FetchedPage(
        url=f"{BASE}/",
        final_url=f"{BASE}/",
        outcome=OK,
        html="<title>Bare Motors - Home</title><p>Cars.</p>",
        collector="t",
    )
    services.router = Fake([bare])
    found = DealerPageData(
        dealership_name="Bare Motors Ltd",
        city="Leeds",
        generic_emails=["sales@bare.example", "john.smith@bare.example"],
        social_links=["https://linkedin.com/in/john", "https://facebook.com/baremotors"],
        team=[TeamMember(name="Pat Doe", title="Owner"), TeamMember(name=" ")],
    )
    services.llm = StubLLM(LLMOutcome(LLMStatus.OK, found))  # type: ignore[assignment]
    result = await audit_site(services, BASE)
    company = result.company
    assert company is not None
    assert company.name == "Bare Motors Ltd"
    assert company.emails == ["sales@bare.example"]
    assert list(company.socials) == ["facebook"]
    assert [(p.name, p.confidence) for p in result.contacts] == [("Pat Doe", 0.6)]


async def test_unavailable_llm_is_noted_once(services: Services) -> None:
    llm = StubLLM(LLMOutcome(LLMStatus.UNAVAILABLE, reason="no API key is configured"))
    services.llm = llm  # type: ignore[assignment]
    services.router = Fake(
        [
            FetchedPage(
                url=f"{BASE}/",
                final_url=f"{BASE}/",
                outcome=OK,
                html="<title>X</title>",
                collector="t",
                links=[PageLink(url=f"{BASE}/a")],
            )
        ]
    )
    result = await audit_site(services, BASE)
    assert result.company is not None
    assert result.company.name == "X"
    assert len(llm.calls) == 1
    assert any("no API key" in note for note in result.notes)


async def test_contact_discovery(services: Services) -> None:
    result = await discover_contacts(services, BASE)
    assert result.status is JobStatus.SUCCEEDED
    assert result.domain == "dealer.example"
    assert result.people
    assert await services.storage.list_contacts("dealer.example")


async def test_suppressed_people_are_not_returned(config: AppConfig, database: Database) -> None:
    probe = Services(
        config,
        ComplianceGuard(config.settings.compliance, config.sources),
        Storage(database, ComplianceGuard(config.settings.compliance, config.sources)),
        Fake(site_pages()),
    )
    names = [p.name for p in (await discover_contacts(probe, BASE, save=False)).people]
    probe.guard = ComplianceGuard(
        config.settings.compliance,
        config.sources,
        do_not_contact=StaticDoNotContact([f"name:{names[0]}"]),
    )
    result = await discover_contacts(probe, BASE, save=False)
    assert names[0] not in [p.name for p in result.people]


# -- signals and discovery -------------------------------------------------------


async def test_signals_are_stored_once(services: Services) -> None:
    found = CollectionResult(
        outcome=OK,
        documents=[
            document("https://a.example.com/1", "Grand opening for a dealer"),
            document("https://a.example.com/2", "Unrelated car news"),
        ],
    )
    services.router = Fake(results=[found])
    first = await monitor_signals(services, SourceType.SEARCH, "dealer", since="7d", limit=3)
    assert first.status is JobStatus.SUCCEEDED
    assert [s.url for s in first.signals] == ["https://a.example.com/1"]
    assert first.new_signals == 1
    assert (await monitor_signals(services, SourceType.SEARCH, "dealer")).new_signals == 0
    assert isinstance(services.router, Fake)
    assert services.router.jobs[0].params == {"limit": 3, "since": "7d"}
    with pytest.raises(ValueError, match="audit-site"):
        await monitor_signals(services, SourceType.WEB, "x")


async def test_rate_limited_monitoring_is_retryable(services: Services) -> None:
    limited = CollectionResult(
        outcome=CollectOutcome.RATE_LIMITED, reason="wait", retry_after_seconds=60
    )
    services.router = Fake(results=[limited])
    result = await monitor_signals(services, SourceType.REDDIT, "photos")
    assert (result.status, result.retry_after_seconds) == (JobStatus.FAILED, 60)


def test_icp_queries_cover_each_entity_before_repeating(services: Services) -> None:
    services.config.icp.geographies = ["Texas"]
    built = icp_queries(services, 4)
    assert len({kind for _, kind in built}) == 4
    assert all(text.endswith("Texas") for text, _ in built)


async def test_discovery_filters_and_keeps_known_companies(services: Services) -> None:
    await services.storage.save_company(
        Company(
            name="Audited Name",
            domain="known.example.com",
            sources=[Provenance(source_url="https://known.example.com", collector="t")],
            confidence=0.9,
        )
    )
    urls = [
        "https://www.facebook.com/a",
        "https://known.example.com/page",
        "https://new.example.com/a",
        "https://new.example.com/b",
    ]
    found = CollectionResult(outcome=OK, documents=[document(u, "Some title") for u in urls])
    services.router = Fake(results=[found])
    result = await discover(services, "used car dealer")
    assert [(c.domain, c.new) for c in result.candidates] == [
        ("known.example.com", False),
        ("new.example.com", True),
    ]
    known = await services.storage.get_company("known.example.com")
    assert known is not None
    assert known.name == "Audited Name"
    new = await services.storage.get_company("new.example.com")
    assert new is not None
    assert new.confidence == 0.2


async def test_discovery_stops_at_the_first_failure(services: Services) -> None:
    limited = CollectionResult(outcome=CollectOutcome.RATE_LIMITED, reason="paused")
    fake = Fake(results=[limited])
    services.router = fake
    result = await discover(services, max_queries=5)
    assert result.status is JobStatus.FAILED
    assert len(fake.jobs) == 1


# -- batches and export -------------------------------------------------------


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "input.csv"
    path.write_text(text, encoding="utf-8-sig")
    return path


def test_input_rows_become_jobs(tmp_path: Path) -> None:
    rows = read_rows(write(tmp_path, "Domain,Name\ndealer.example,A\n,\nhttps://b.example/x,B\n"))
    built = build_jobs("dealer_site_audit", rows)
    assert [j.target for j in built] == ["https://dealer.example", "https://b.example/x"]
    signals = build_jobs("signal_monitor", [{"query": "q", "source": "reddit", "since": "7d"}])
    assert signals[0].source_type is SourceType.REDDIT
    assert signals[0].params == {"pipeline": "signal_monitor", "since": "7d"}


@pytest.mark.parametrize(
    ("pipeline", "rows", "message"),
    [
        ("nope", [{"url": "a.example"}], "unknown pipeline"),
        ("dealer_site_audit", [], "no rows"),
        ("dealer_site_audit", [{"name": "x"}], "line 2"),
        ("dealer_site_audit", [{"url": "a.example"}, {"url": "localhost"}], "line 3"),
        ("signal_monitor", [{"query": "q", "source": "web"}], "platform"),
        ("signal_monitor", [{"query": "q", "source": "tiktok"}], "line 2"),
        ("dealer_discovery", [{"url": "a.example"}], "query column"),
    ],
)
def test_bad_input_is_rejected(pipeline: str, rows: list[dict[str, str]], message: str) -> None:
    with pytest.raises(InputError, match=message):
        build_jobs(pipeline, rows)


def test_missing_file_is_an_input_error(tmp_path: Path) -> None:
    with pytest.raises(InputError, match="cannot read"):
        read_rows(tmp_path / "absent.csv")


async def test_batch_runs_and_resumes(services: Services, tmp_path: Path) -> None:
    path = write(tmp_path, "url\ndealer.example\n")
    fake = services.router
    assert isinstance(fake, Fake)
    (first,) = await run_batch(services, "dealer_site_audit", path)
    (second,) = await run_batch(services, "dealer_site_audit", path)
    assert first.outcome.status is JobStatus.SUCCEEDED
    assert second.resumed
    assert len(fake.crawls) == 1


async def test_csv_export_is_safe_for_spreadsheets(services: Services, tmp_path: Path) -> None:
    await services.storage.save_company(
        Company(
            name='=HYPERLINK("http://evil.example")',
            domain="a.example",
            phone="+1 555 0100",
            sources=[Provenance(source_url="https://a.example", collector="t")],
            confidence=0.5,
        )
    )
    path = tmp_path / "out" / "companies.csv"
    assert await services.storage.export_csv(RecordKind.COMPANIES, path) == 1
    with path.open(encoding="utf-8-sig", newline="") as handle:
        (row,) = list(csv.DictReader(handle))
    assert row["name"].startswith("'=")
    assert row["phone"] == "'+1 555 0100"
    assert row["type"] == ""
    assert row["sources"].startswith("[{")
    assert not list(path.parent.glob("*.partial"))


async def test_empty_export_still_has_headers(services: Services, tmp_path: Path) -> None:
    path = tmp_path / "signals.csv"
    assert await services.storage.export_csv(RecordKind.SIGNALS, path) == 0
    assert path.read_text(encoding="utf-8-sig").startswith("company_domain,")


def test_search_and_listing_sites_are_not_dealers() -> None:
    from spyne_gtm.pipelines.dealer_discovery import is_not_dealer

    assert is_not_dealer("exa.ai")
    assert is_not_dealer("www.cars.com")
    assert is_not_dealer("search.yahoo.com")
    assert not is_not_dealer("longmotors.com")
    assert not is_not_dealer("notcars.com")
