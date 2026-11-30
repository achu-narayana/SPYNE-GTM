"""Audit one dealer website: who they are, what they sell with and how it looks."""

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from urllib.parse import urljoin

from bs4 import BeautifulSoup
from pydantic import Field

from spyne_gtm.collectors.page_base import FetchOptions, to_document
from spyne_gtm.core.models import (
    CollectOutcome,
    Company,
    Contact,
    FetchedPage,
    JobStatus,
    Location,
    Record,
    Signal,
    SignalType,
    SourceType,
    TechHit,
)
from spyne_gtm.core.urls import domain_matches, normalize_domain
from spyne_gtm.extractors.contact_extractor import ContactData, extract_contacts, social_links
from spyne_gtm.extractors.css_schemas import extract_with_css
from spyne_gtm.extractors.llm_extractor import DEALER_INSTRUCTION, DealerPageData, LLMStatus
from spyne_gtm.extractors.pages import PageType, classify_url
from spyne_gtm.extractors.signals import signal_terms, signals_from_document
from spyne_gtm.extractors.tech_stack import detect_tech
from spyne_gtm.extractors.vehicle_page import (
    InventoryEstimate,
    aggregate_photo_audit,
    analyze_vdp,
    estimate_inventory,
)
from spyne_gtm.pipelines.runtime import Services, job_status

_USABLE = (CollectOutcome.OK, CollectOutcome.INCOMPLETE)
_METHOD_RANK = {"json_ld": 3, "network_json": 2, "page_text": 1}
#: Pages whose contact details describe the business, in order of trust.
_BUSINESS_PAGES = (PageType.CONTACT, PageType.ABOUT, PageType.TEAM)


class PageSummary(Record):
    url: str
    type: str
    outcome: CollectOutcome
    collector: str
    reason: str = ""


class AuditResult(Record):
    url: str
    status: JobStatus
    reason: str = ""
    company: Company | None = None
    contacts: list[Contact] = Field(default_factory=list)
    signals: list[Signal] = Field(default_factory=list)
    pages: list[PageSummary] = Field(default_factory=list)
    inventory_method: str | None = None
    notes: list[str] = Field(default_factory=list)


@dataclass
class _Profile:
    data: ContactData = field(default_factory=ContactData)
    llm_used: bool = False


def _kind(page: FetchedPage, home: FetchedPage) -> PageType | None:
    """The page's type; ``None`` stands for the home page."""
    return None if page is home else classify_url(page.final_url)


def _site_name(home: FetchedPage, domain: str) -> str:
    soup = BeautifulSoup(home.html, "lxml")
    meta = soup.find("meta", attrs={"property": "og:site_name"})
    if meta and str(meta.get("content") or "").strip():
        return str(meta.get("content")).strip()
    title = soup.title.get_text(strip=True) if soup.title else ""
    title = re.split(r"\s[|\-–—]\s", title)[0]  # noqa: RUF001
    return title.strip() or domain


def _merge_contacts(target: ContactData, new: ContactData) -> None:
    target.name = target.name or new.name
    target.phone = target.phone or new.phone
    target.emails = list(dict.fromkeys([*target.emails, *new.emails]))
    target.socials = {**new.socials, **target.socials}
    target.locations += [item for item in new.locations if item not in target.locations]
    known = {person.key for person in target.people}
    target.people += [person for person in new.people if person.key not in known]


def profile_pages(
    services: Services, home: FetchedPage, pages: Sequence[FetchedPage], domain: str
) -> _Profile:
    order = [home] + [
        page
        for wanted in _BUSINESS_PAGES
        for page in pages
        if page is not home and classify_url(page.final_url) is wanted
    ]
    profile = _Profile()
    for page in order:
        _merge_contacts(profile.data, extract_contacts(page, domain, services.guard))
    return profile


async def _fill_with_llm(
    services: Services,
    profile: _Profile,
    home: FetchedPage,
    pages: Sequence[FetchedPage],
    domain: str,
    notes: list[str],
) -> None:
    """Ask the model only for what structured data did not give."""
    if services.llm is None:
        return
    data = profile.data
    wanted: list[FetchedPage] = []
    if not data.locations or data.name is None:
        contact = next((p for p in pages if classify_url(p.final_url) is PageType.CONTACT), home)
        wanted.append(contact)
    if not data.people:
        wanted += [p for p in pages if classify_url(p.final_url) is PageType.TEAM][:1]
    for page in wanted:
        outcome = await services.llm.extract(
            page.markdown, DealerPageData, DEALER_INSTRUCTION, url=page.final_url
        )
        if outcome.status not in (LLMStatus.OK, LLMStatus.CACHED) or outcome.data is None:
            notes.append(f"LLM extraction {outcome.status.value}: {outcome.reason}")
            if outcome.status in (LLMStatus.UNAVAILABLE, LLMStatus.OVER_BUDGET):
                return
            continue
        found = outcome.data
        profile.llm_used = True
        data.name = data.name or found.dealership_name
        team = classify_url(page.final_url) is PageType.TEAM
        data.phone = data.phone or (None if team else found.business_phone)
        location = Location(
            address=found.street_address,
            city=found.city,
            region=found.region,
            postal_code=found.postal_code,
        )
        if not data.locations and any(location.model_dump().values()):
            data.locations.append(location)
        data.emails = list(
            dict.fromkeys(
                [*data.emails, *filter(services.guard.is_generic_email, found.generic_emails)]
            )
        )
        data.socials = {**social_links(found.social_links), **data.socials}
        for member in found.team:
            if not member.name.strip():
                continue
            person = Contact(
                name=member.name,
                title=member.title,
                company_domain=domain,
                source=SourceType.WEB,
                provenance=page.provenance,
                confidence=0.6,
            )
            if services.guard.may_keep_contact(person) and all(
                person.key != other.key for other in data.people
            ):
                data.people.append(services.guard.sanitize_contact(person))


async def _vehicle_pages(
    services: Services, pages: Sequence[FetchedPage], domain: str, options: FetchOptions
) -> list[FetchedPage]:
    """Crawled vehicle pages, else a sample linked from a recognised inventory layout."""
    found = [p for p in pages if classify_url(p.final_url) is PageType.VDP]
    if found:
        return found
    links: list[str] = []
    for page in pages:
        if result := extract_with_css(page):
            for item in result[1]:
                if href := item.get("url"):
                    url = urljoin(page.final_url, str(href))
                    try:
                        same_site = domain_matches(normalize_domain(url), domain)
                    except ValueError:
                        continue
                    if same_site:
                        links.append(url)
    sample = list(dict.fromkeys(links))[: services.config.settings.crawl.vdp_sample_size]
    if not sample:
        return []
    fetched = await services.router.fetch_many(sample, options)
    return [p for p in fetched if p.outcome in _USABLE and p.html]


def _best_inventory(pages: Sequence[FetchedPage]) -> InventoryEstimate | None:
    estimates = [e for page in pages if (e := estimate_inventory(page))]
    return max(estimates, key=lambda e: (_METHOD_RANK[e.method], e.count), default=None)


def _confidence(company_name_found: bool, details: list[bool]) -> float:
    """A rough share of what a complete audit would have found."""
    score = 0.4 + (0.2 if company_name_found else 0) + 0.1 * sum(details)
    return round(min(score, 0.9), 2)


async def audit_site(
    services: Services, url: str, *, options: FetchOptions | None = None, save: bool = True
) -> AuditResult:
    if "://" not in url:
        url = f"https://{url}"
    options = options or FetchOptions()
    crawled = await services.router.crawl_site(url, options)
    summaries = [
        PageSummary(
            url=p.url,
            type=classify_url(p.final_url).value,
            outcome=p.outcome,
            collector=p.collector,
            reason=p.reason,
        )
        for p in crawled
    ]
    home = crawled[0]
    usable = [p for p in crawled if p.outcome in _USABLE and p.html]
    if home not in usable:
        status = job_status(home.outcome)
        if status is JobStatus.SUCCEEDED:
            status = JobStatus.FAILED  # usable outcome with no content
        reason = home.reason or home.outcome.value
        return AuditResult(url=url, status=status, reason=reason, pages=summaries)

    domain = normalize_domain(home.final_url)
    notes: list[str] = []
    profile = profile_pages(services, home, usable, domain)
    await _fill_with_llm(services, profile, home, usable, domain, notes)
    data = profile.data

    vehicles = await _vehicle_pages(services, usable, domain, options)
    fingerprints = services.config.fingerprints.fingerprints
    audit = aggregate_photo_audit([analyze_vdp(p, fingerprints) for p in vehicles])
    if not vehicles:
        notes.append("no vehicle pages were sampled, so the photo audit is unknown")
    vendors = [*services.config.icp.photo_vendors, *services.config.icp.competitors]
    tech: dict[tuple[str, str], TechHit] = {}
    for page in [*usable, *(p for p in vehicles if p not in usable)]:
        for hit in detect_tech(page, fingerprints, vendor_names=vendors):
            tech.setdefault((hit.name.casefold(), hit.category), hit)

    by_type: dict[PageType, list[FetchedPage]] = {}
    for page in usable:
        by_type.setdefault(classify_url(page.final_url), []).append(page)
    inventory_pages = by_type.get(PageType.INVENTORY, [])
    inventory = _best_inventory(inventory_pages)

    def first_url(kind: PageType) -> str | None:
        return by_type[kind][0].final_url if kind in by_type else None

    used = {p.final_url: p for p in [*usable, *vehicles]}
    company = Company(
        name=data.name or _site_name(home, domain),
        domain=domain,
        locations=data.locations,
        phone=data.phone,
        emails=data.emails,
        socials=data.socials,
        tech_stack=list(tech.values()),
        inventory_count=inventory.count if inventory else None,
        inventory_urls=[p.final_url for p in inventory_pages],
        careers_url=first_url(PageType.CAREERS),
        team_page_url=first_url(PageType.TEAM),
        photo_audit=audit if vehicles else None,
        sources=[p.provenance for p in used.values()],
        confidence=_confidence(
            data.name is not None,
            [inventory is not None, bool(vehicles), bool(data.phone), bool(data.locations)],
        ),
    )

    terms = {SignalType.HIRING: signal_terms(services.config.icp)[SignalType.HIRING]}
    signals = [
        signal
        for page in by_type.get(PageType.CAREERS, [])
        for signal in signals_from_document(
            to_document(page), terms, job_listing=True, company_domain=domain
        )
    ]
    if save:
        for page in used.values():
            await services.storage.save_document(to_document(page))
        company = await services.storage.save_company(company)
        for person in data.people:
            await services.storage.save_contact(person)
        for signal in signals:
            await services.storage.save_signal(signal)
    else:
        company = services.guard.sanitize_company(company)

    failed = sum(p.outcome not in _USABLE for p in crawled)
    if failed:
        notes.append(f"{failed} of {len(crawled)} pages could not be read; see pages")
    return AuditResult(
        url=url,
        status=JobStatus.SUCCEEDED,
        company=company,
        contacts=data.people,
        signals=signals,
        pages=summaries,
        inventory_method=inventory.method if inventory else None,
        notes=notes,
    )
