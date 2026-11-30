"""Finds a site's news or blog source and reads its posts (RSS, Atom or an HTML listing)."""

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from spyne_gtm.core.models import content_hash
from spyne_gtm.core.urls import domain_matches, normalize_domain
from spyne_gtm.sales.sanitize import clean_text

FEED_PATHS = ("/feed", "/rss", "/feed.xml", "/rss.xml", "/atom.xml")
NEWS_WORDS = re.compile(r"\b(news|blog|press|events?|specials|updates|announcements)\b", re.I)
POST_PATH = re.compile(r"/(news|blog|posts?|press|events?|specials|articles?)/[^/?#]+", re.I)
MAX_POSTS = 30


@dataclass(frozen=True)
class Post:
    url: str
    title: str
    summary: str
    published_at: datetime | None

    @property
    def id(self) -> str:
        return content_hash(self.url)[:32]


def _same_site(url: str, domain: str) -> bool:
    try:
        return domain_matches(normalize_domain(url), domain)
    except ValueError:
        return False


def discover_sources(home_html: str, home_url: str, domain: str) -> list[tuple[str, str]]:
    """Feeds and news pages linked from the home page, as (kind, url), feeds first."""
    soup = BeautifulSoup(home_html, "lxml")
    found: list[tuple[str, str]] = []
    for link in soup.find_all("link", attrs={"rel": True, "href": True}):
        kind = str(link.get("type", ""))
        if "rss" in kind or "atom" in kind:
            url = urljoin(home_url, str(link["href"]))
            if _same_site(url, domain):
                found.append(("feed", url))
    for anchor in soup.find_all("a", href=True):
        text = anchor.get_text(" ", strip=True)
        url = urljoin(home_url, str(anchor["href"])).split("#")[0]
        path = urlsplit(url).path
        if (
            _same_site(url, domain)
            and (NEWS_WORDS.search(text) or NEWS_WORDS.search(path))
            and (not POST_PATH.search(path))
        ):
            found.append(("page", url))
    unique: dict[str, tuple[str, str]] = {}
    for kind, url in found:
        unique.setdefault(url, (kind, url))
    return sorted(unique.values(), key=lambda item: item[0] != "feed")[:4]


def _date(text: str | None) -> datetime | None:
    if not text:
        return None
    text = text.strip()
    try:
        return parsedate_to_datetime(text)
    except (TypeError, ValueError):
        pass
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_feed(xml_text: str, base_url: str, domain: str) -> list[Post]:
    """RSS 2.0 or Atom. Entities are not expanded, and the input is size-capped by the fetcher."""
    if "<!ENTITY" in xml_text[:2000]:
        return []
    try:
        root = ET.fromstring(xml_text)  # noqa: S314 - DTD entities refused above
    except ET.ParseError:
        return []
    posts = []
    for item in root.iter():
        if _local(item.tag) not in {"item", "entry"}:
            continue
        fields: dict[str, str] = {}
        for child in item:
            name = _local(child.tag)
            if name == "link":
                fields.setdefault("link", child.get("href") or (child.text or ""))
            elif child.text:
                fields.setdefault(name, child.text)
        url = urljoin(base_url, fields.get("link", "").strip())
        title = clean_text(fields.get("title", ""), limit=200)
        if not url or not title or not _same_site(url, domain):
            continue
        summary_html = (
            fields.get("description") or fields.get("summary") or fields.get("content", "")
        )
        summary = clean_text(BeautifulSoup(summary_html, "lxml").get_text(" "), limit=500)
        published = _date(fields.get("pubDate") or fields.get("published") or fields.get("updated"))
        posts.append(Post(url, title, summary, published))
    return posts[:MAX_POSTS]


def parse_listing(html: str, base_url: str, domain: str) -> list[Post]:
    """Posts on an HTML news page: <article> blocks, else links that look like post pages."""
    soup = BeautifulSoup(html, "lxml")
    for hidden in soup.select("[hidden], [style*='display:none'], [style*='display: none']"):
        hidden.decompose()  # hidden text is not what visitors see
    posts: list[Post] = []
    seen: set[str] = set()
    for article in soup.find_all("article"):
        anchor = article.find("a", href=True)
        heading = article.find(["h1", "h2", "h3", "h4"])
        if anchor is None:
            continue
        url = urljoin(base_url, str(anchor["href"])).split("#")[0]
        title = clean_text((heading or anchor).get_text(" ", strip=True), limit=200)
        time_tag = article.find("time")
        published = (
            _date(str(time_tag.get("datetime"))) if time_tag and time_tag.get("datetime") else None
        )
        paragraph = article.find("p")
        summary = clean_text(paragraph.get_text(" ", strip=True), limit=500) if paragraph else ""
        if url not in seen and title and _same_site(url, domain):
            seen.add(url)
            posts.append(Post(url, title, summary, published))
    if not posts:
        for anchor in soup.find_all("a", href=True):
            url = urljoin(base_url, str(anchor["href"])).split("#")[0]
            title = clean_text(anchor.get_text(" ", strip=True), limit=200)
            if (
                url not in seen
                and len(title) >= 12
                and POST_PATH.search(urlsplit(url).path)
                and _same_site(url, domain)
            ):
                seen.add(url)
                posts.append(Post(url, title, "", None))
    return posts[:MAX_POSTS]
