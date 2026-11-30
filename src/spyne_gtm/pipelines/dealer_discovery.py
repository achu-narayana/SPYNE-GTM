"""Find candidate companies by web search.

Candidates are leads to audit, not confirmed dealers: search results include
directories and articles. Each is stored with low confidence.
"""

from urllib.parse import urlsplit

from pydantic import Field

from spyne_gtm.collectors.search_collector import SearchCollector
from spyne_gtm.core.compliance import platform_for_host
from spyne_gtm.core.models import (
    CollectOutcome,
    Company,
    CompanyType,
    JobStatus,
    Provenance,
    Record,
    SourceType,
)
from spyne_gtm.core.urls import domain_matches, normalize_domain
from spyne_gtm.pipelines.runtime import Services, job_status

CANDIDATE_CONFIDENCE = 0.2
#: Search engines, listing sites and review sites: never a dealer's own website.
NOT_DEALER_HOSTS = (
    "exa.ai",
    "google.com",
    "bing.com",
    "duckduckgo.com",
    "yahoo.com",
    "yelp.com",
    "cars.com",
    "cargurus.com",
    "autotrader.com",
    "carfax.com",
    "edmunds.com",
    "kbb.com",
    "truecar.com",
    "carvana.com",
    "craigslist.org",
    "bbb.org",
    "mapquest.com",
    "yellowpages.com",
    "wikipedia.org",
    "reddit.com",
)


def is_not_dealer(host: str) -> bool:
    return any(domain_matches(host.lower().removeprefix("www."), d) for d in NOT_DEALER_HOSTS)


class Candidate(Record):
    domain: str
    url: str
    title: str
    query: str
    type: CompanyType | None = None
    new: bool = True


class DiscoveryResult(Record):
    status: JobStatus
    reason: str = ""
    retry_after_seconds: float | None = None
    queries_run: list[str] = Field(default_factory=list)
    candidates: list[Candidate] = Field(default_factory=list)


def icp_queries(services: Services, maximum: int) -> list[tuple[str, CompanyType]]:
    """Queries built from the ICP: one term per entity type in turn, per geography."""
    icp = services.config.icp
    rounds = max((len(terms) for terms in icp.entities.values()), default=0)
    built = [
        (f"{terms[index]} {place}".strip(), kind)
        for index in range(rounds)
        for place in (icp.geographies or [""])
        for kind, terms in icp.entities.items()
        if index < len(terms)
    ]
    return built[:maximum]


async def discover(
    services: Services,
    query: str | None = None,
    *,
    limit: int = 10,
    max_queries: int = 3,
    save: bool = True,
) -> DiscoveryResult:
    """Run one query, or up to ``max_queries`` built from the ICP configuration."""
    queries: list[tuple[str, CompanyType | None]] = (
        [(query, None)] if query else list(icp_queries(services, max_queries))
    )
    search = SearchCollector(services.router)
    candidates: dict[str, Candidate] = {}
    result = DiscoveryResult(status=JobStatus.SUCCEEDED)
    for text, kind in queries:
        if len(candidates) >= limit:
            break
        collected = await search.search(text, limit=limit)
        if collected.outcome is not CollectOutcome.OK:
            # Search allowances are small: stop at the first failure.
            result.status = job_status(collected.outcome)
            result.reason = collected.reason
            result.retry_after_seconds = collected.retry_after_seconds
            break
        result.queries_run = [*result.queries_run, text]
        for document in collected.documents:
            host = urlsplit(document.url).hostname or ""
            if len(candidates) >= limit or platform_for_host(host) or is_not_dealer(host):
                continue
            if not services.guard.check(SourceType.WEB, document.url).allowed:
                continue
            domain = normalize_domain(document.url)
            if domain in candidates:
                continue
            title = (document.title or "").strip() or domain
            known = await services.storage.get_company(domain) is not None
            candidates[domain] = Candidate(
                domain=domain,
                url=document.url,
                title=title,
                query=text,
                type=kind,
                new=not known,
            )
            # A known company keeps what an audit found out about it.
            if save and not known:
                await services.storage.save_company(
                    Company(
                        name=title,
                        domain=domain,
                        type=kind,
                        sources=[
                            Provenance(
                                source_url=document.url,
                                collector=document.collector_used,
                                fetched_at=document.fetched_at,
                            )
                        ],
                        confidence=CANDIDATE_CONFIDENCE,
                    )
                )
    result.candidates = list(candidates.values())
    return result
