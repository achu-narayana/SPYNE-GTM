"""Publicly listed business contacts from a company's own website."""

from pydantic import Field

from spyne_gtm.core.models import CollectOutcome, Contact, JobStatus, Record
from spyne_gtm.core.urls import normalize_domain
from spyne_gtm.pipelines.dealer_site_audit import profile_pages
from spyne_gtm.pipelines.runtime import Services, job_status

MAX_PAGES = 12


class ContactResult(Record):
    url: str
    status: JobStatus
    reason: str = ""
    domain: str | None = None
    phone: str | None = None
    emails: list[str] = Field(default_factory=list)
    people: list[Contact] = Field(default_factory=list)


async def discover_contacts(services: Services, url: str, *, save: bool = True) -> ContactResult:
    """Reads the home page and the pages it links to: contact, about and team.

    Only generic mailboxes, the business phone and names with titles are returned.
    """
    if "://" not in url:
        url = f"https://{url}"
    crawled = await services.router.crawl_site(url, max_depth=1, max_pages=MAX_PAGES)
    usable = [
        p for p in crawled if p.outcome in (CollectOutcome.OK, CollectOutcome.INCOMPLETE) and p.html
    ]
    home = crawled[0]
    if home not in usable:
        status = job_status(home.outcome)
        if status is JobStatus.SUCCEEDED:
            status = JobStatus.FAILED
        return ContactResult(url=url, status=status, reason=home.reason or home.outcome.value)
    domain = normalize_domain(home.final_url)
    data = profile_pages(services, home, usable, domain).data
    people = [p for p in data.people if services.guard.may_keep_contact(p)]
    if save:
        for person in people:
            await services.storage.save_contact(person)
    return ContactResult(
        url=url,
        status=JobStatus.SUCCEEDED,
        domain=domain,
        phone=data.phone,
        emails=data.emails,
        people=people,
    )
