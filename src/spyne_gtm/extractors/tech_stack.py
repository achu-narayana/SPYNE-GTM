"""Detect CMS, dealer platform, photo and 360 vendors from the resources a page uses."""

import re
from collections.abc import Sequence
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from spyne_gtm.core.config import Fingerprint
from spyne_gtm.core.models import FetchedPage, TechHit
from spyne_gtm.core.urls import domain_matches

_RESOURCE_ATTRS = (
    ("script", "src"),
    ("iframe", "src"),
    ("iframe", "data-src"),
    ("img", "src"),
    ("img", "data-src"),
    ("link", "href"),
    ("source", "src"),
    ("video", "src"),
)
_MAX_EVIDENCE = 300


def resource_urls(page: FetchedPage) -> list[str]:
    """Absolute URLs of resources the page embeds or loaded. Plain links are excluded."""
    soup = BeautifulSoup(page.html, "lxml")
    urls: list[str] = []
    for tag, attribute in _RESOURCE_ATTRS:
        for element in soup.find_all(tag):
            if tag == "link" and "canonical" in (element.get("rel") or []):
                continue
            if value := element.get(attribute):
                urls.append(urljoin(page.final_url, str(value).strip()))
    urls += [response.url for response in page.network]
    return list(dict.fromkeys(u for u in urls if u.startswith(("http://", "https://"))))


def _match(fingerprint: Fingerprint, urls: Sequence[str], html: str) -> str | None:
    for url in urls:
        host = (urlsplit(url).hostname or "").lower()
        if any(domain_matches(host, d.lower()) for d in fingerprint.hosts) or any(
            part.lower() in url.lower() for part in fingerprint.url_contains
        ):
            return url
    return next((m for m in fingerprint.html_contains if m.lower() in html), None)


def detect_tech(
    page: FetchedPage,
    fingerprints: Sequence[Fingerprint],
    *,
    vendor_names: Sequence[str] = (),
) -> list[TechHit]:
    """``vendor_names`` (from the ICP config) match as a whole word in a third-party host."""
    urls = resource_urls(page)
    html = page.html.lower()
    hits = [
        TechHit(
            name=f.name,
            category=f.category,
            evidence=evidence[:_MAX_EVIDENCE],
            source_url=page.final_url,
        )
        for f in fingerprints
        if (evidence := _match(f, urls, html))
    ]
    own_host = urlsplit(page.final_url).hostname or ""
    for name in vendor_names:
        token = re.sub(r"[^a-z0-9]", "", name.lower())
        if len(token) < 3:
            continue
        for url in urls:
            host = (urlsplit(url).hostname or "").lower()
            labels = host.replace("-", "").split(".")
            if host != own_host and token in labels:
                if all(hit.name.casefold() != name.casefold() for hit in hits):
                    hits.append(
                        TechHit(
                            name=name,
                            category="named_vendor",
                            evidence=url[:_MAX_EVIDENCE],
                            source_url=page.final_url,
                        )
                    )
                break
    return hits
