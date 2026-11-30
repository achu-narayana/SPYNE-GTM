"""Business contact details from a dealer page.

Only generic mailboxes and numbers published for the business are returned. On
team pages, telephone links are ignored because they usually belong to people.
"""

import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import unquote, urlsplit

from bs4 import BeautifulSoup

from spyne_gtm.core.compliance import ComplianceGuard
from spyne_gtm.core.models import Contact, FetchedPage, Location, SourceType
from spyne_gtm.core.urls import domain_matches
from spyne_gtm.extractors.pages import PageType, classify_url
from spyne_gtm.extractors.structured import ORGANIZATION_TYPES, json_ld, of_type, text_of

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_SOCIAL_HOSTS = {
    "facebook.com": "facebook",
    "instagram.com": "instagram",
    "linkedin.com": "linkedin",
    "youtube.com": "youtube",
    "twitter.com": "twitter",
    "x.com": "twitter",
    "tiktok.com": "tiktok",
}
_NOT_PROFILES = re.compile(
    r"^/?$|^/(?:sharer?|share\.php|intent|dialog|watch|embed|plugins|tr|hashtag|search|p|reel)"
    r"(?:[/.]|$)|^/sharearticle",
    re.IGNORECASE,
)


@dataclass
class ContactData:
    name: str | None = None
    phone: str | None = None
    emails: list[str] = field(default_factory=list)
    socials: dict[str, str] = field(default_factory=dict)
    locations: list[Location] = field(default_factory=list)
    people: list[Contact] = field(default_factory=list)


def _clean_phone(value: str | None) -> str | None:
    if not value:
        return None
    digits = re.sub(r"\D", "", value)
    return " ".join(value.split()) if 7 <= len(digits) <= 15 else None


def _location(address: Any) -> Location | None:
    if isinstance(address, str):
        return Location(address=" ".join(address.split())) if address.strip() else None
    if not isinstance(address, dict):
        return None
    location = Location(
        address=text_of(address.get("streetAddress")),
        city=text_of(address.get("addressLocality")),
        region=text_of(address.get("addressRegion")),
        postal_code=text_of(address.get("postalCode")),
        country=text_of(address.get("addressCountry")),
    )
    return location if any(location.model_dump().values()) else None


def social_links(urls: list[str]) -> dict[str, str]:
    """First profile link per network. Share widgets and personal profiles are skipped."""
    found: dict[str, str] = {}
    for url in urls:
        parts = urlsplit(url.strip())
        host = (parts.hostname or "").lower()
        network = next((n for d, n in _SOCIAL_HOSTS.items() if domain_matches(host, d)), None)
        if network is None or parts.scheme not in {"http", "https"}:
            continue
        if _NOT_PROFILES.search(parts.path) or (
            network == "linkedin" and not parts.path.startswith("/company/")
        ):
            continue
        found.setdefault(network, url.strip())
    return found


def extract_contacts(page: FetchedPage, company_domain: str, guard: ComplianceGuard) -> ContactData:
    soup = BeautifulSoup(page.html, "lxml")
    nodes = json_ld(page.html)
    data = ContactData()
    team_page = classify_url(page.final_url) is PageType.TEAM

    for org in of_type(nodes, ORGANIZATION_TYPES):
        data.name = data.name or text_of(org.get("name"))
        data.phone = data.phone or _clean_phone(text_of(org.get("telephone")))
        addresses = org.get("address")
        for address in addresses if isinstance(addresses, list) else [addresses]:
            if (location := _location(address)) and location not in data.locations:
                data.locations.append(location)

    anchors = [str(a["href"]) for a in soup.find_all("a", href=True)]
    if data.phone is None and not team_page:
        # Only numbers in the site header or footer are taken to be the business line.
        for link in soup.select('header a[href^="tel:"], footer a[href^="tel:"]'):
            if phone := _clean_phone(unquote(str(link["href"])[4:])):
                data.phone = phone
                break

    candidates = [unquote(h[7:].split("?")[0]) for h in anchors if h.lower().startswith("mailto:")]
    candidates += _EMAIL.findall(soup.get_text(" "))
    candidates += [
        value for org in of_type(nodes, ORGANIZATION_TYPES) if (value := text_of(org.get("email")))
    ]
    emails = (c.strip().removeprefix("mailto:").lower() for c in candidates)
    data.emails = list(dict.fromkeys(e for e in emails if guard.is_generic_email(e)))

    same_as: list[str] = []
    for org in of_type(nodes, ORGANIZATION_TYPES):
        value = org.get("sameAs")
        same_as += [
            v for v in (value if isinstance(value, list) else [value]) if isinstance(v, str)
        ]
    data.socials = social_links(same_as + anchors)

    for person in of_type(nodes, "Person"):
        name, title = text_of(person.get("name")), text_of(person.get("jobTitle"))
        if not name or not title:  # authors and reviewers have no job title
            continue
        url = text_of(person.get("url"))
        contact = Contact(
            name=name,
            title=title,
            company_domain=company_domain,
            profile_url=url if url and url.startswith(("http://", "https://")) else None,
            source=SourceType.WEB,
            provenance=page.provenance,
            confidence=0.8,
        )
        if guard.may_keep_contact(contact) and all(contact.key != p.key for p in data.people):
            data.people.append(guard.sanitize_contact(contact))
    return data
