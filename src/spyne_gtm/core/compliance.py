"""Compliance rules: what may be collected, and what may be kept.

Structured records pass through :class:`ComplianceGuard` before storage. Raw page
content is not rewritten; it is limited by the retention period.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit

from spyne_gtm.core.config import HIGH_RISK_SOURCES, ComplianceSettings, SourcesConfig
from spyne_gtm.core.models import Company, Contact, Signal, SourceType
from spyne_gtm.core.urls import domain_matches, normalize_domain

PLATFORM_DOMAINS: dict[str, SourceType] = {
    "linkedin.com": SourceType.LINKEDIN,
    "lnkd.in": SourceType.LINKEDIN,
    "facebook.com": SourceType.FACEBOOK,
    "fb.com": SourceType.FACEBOOK,
    "fb.watch": SourceType.FACEBOOK,
    "instagram.com": SourceType.INSTAGRAM,
    "twitter.com": SourceType.TWITTER,
    "x.com": SourceType.TWITTER,
    "t.co": SourceType.TWITTER,
    "reddit.com": SourceType.REDDIT,
    "redd.it": SourceType.REDDIT,
    "youtube.com": SourceType.YOUTUBE,
    "youtu.be": SourceType.YOUTUBE,
    "github.com": SourceType.GITHUB,
}

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE = re.compile(r"(?<![\w/])\+?\(?\d(?:[\s().-]{0,2}\d){9,14}(?![\w/])")
_PERSONAL_PROFILE = re.compile(r"linkedin\.com/in/", re.IGNORECASE)


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str = ""


class DoNotContact(Protocol):
    """Hook for suppression lists. Replace with a CRM-backed implementation later."""

    def is_listed(
        self, *, domain: str | None = None, name: str | None = None, email: str | None = None
    ) -> bool: ...


class StaticDoNotContact:
    """Suppression list of emails, domains and ``name:Full Name`` entries."""

    def __init__(self, entries: Iterable[str] = ()) -> None:
        self._emails: set[str] = set()
        self._domains: set[str] = set()
        self._names: set[str] = set()
        for raw in entries:
            entry = raw.strip()
            if not entry or entry.startswith("#"):
                continue
            if entry.lower().startswith("name:"):
                self._names.add(self._name_key(entry[5:]))
            elif "@" in entry:
                self._emails.add(entry.casefold())
            else:
                self._domains.add(normalize_domain(entry))

    @staticmethod
    def _name_key(name: str) -> str:
        return " ".join(name.split()).casefold()

    @classmethod
    def from_file(cls, path: Path) -> "StaticDoNotContact":
        # A missing list must fail loudly rather than suppress nobody.
        return cls(path.read_text(encoding="utf-8-sig").splitlines())

    def is_listed(
        self, *, domain: str | None = None, name: str | None = None, email: str | None = None
    ) -> bool:
        if email is not None:
            address = email.strip().casefold()
            if address in self._emails:
                return True
            domain = domain or address.rpartition("@")[2]
        if domain is not None and any(domain_matches(domain, d) for d in self._domains):
            return True
        return name is not None and self._name_key(name) in self._names


def platform_for_host(host: str) -> SourceType | None:
    return next(
        (source for domain, source in PLATFORM_DOMAINS.items() if domain_matches(host, domain)),
        None,
    )


class ComplianceGuard:
    def __init__(
        self,
        settings: ComplianceSettings,
        sources: SourcesConfig,
        *,
        allow_high_risk: bool = False,
        do_not_contact: DoNotContact | None = None,
    ) -> None:
        self._sources = sources
        self._allow_high_risk = allow_high_risk
        self._blocklist = [normalize_domain(d) for d in settings.domain_blocklist]
        self._allowlist = [normalize_domain(d) for d in settings.domain_allowlist]
        self._mailboxes = {m.casefold() for m in settings.generic_mailboxes}
        if do_not_contact is None:
            path = settings.do_not_contact_file
            do_not_contact = StaticDoNotContact.from_file(path) if path else StaticDoNotContact()
        self.do_not_contact = do_not_contact

    # -- collection gate -------------------------------------------------

    def check(self, source: SourceType, target: str) -> Decision:
        """Decide whether a job may run. ``target`` is a URL or a search query.

        A URL on a platform domain is judged as that platform too, so a generic
        web job cannot be used to reach a high-risk site.
        """
        involved = [source]
        try:
            parts = urlsplit(target.strip())
            is_url = parts.scheme.lower() in {"http", "https"}
            if is_url:
                _ = parts.port  # raises for a port that is not a number up to 65535
        except ValueError:
            return Decision(False, "target is not a valid URL")
        if source is SourceType.WEB and not is_url:
            return Decision(False, "a web job needs a full http(s) URL")
        if is_url:
            try:
                host = normalize_domain(target)
            except ValueError:
                return Decision(False, "target URL has no valid public domain name")
            if any(domain_matches(host, d) for d in self._blocklist):
                return Decision(False, f"{host} is on the domain blocklist")
            if self._allowlist and not any(domain_matches(host, d) for d in self._allowlist):
                return Decision(False, f"{host} is not on the domain allowlist")
            platform = platform_for_host(host)
            if platform is not None and platform != source:
                involved.append(platform)
        for item in involved:
            rule = self._sources.sources[item]
            if not rule.enabled:
                return Decision(False, f"source {item} is disabled")
            high = rule.tos_risk == "high" or item in HIGH_RISK_SOURCES
            if high and not self._allow_high_risk:
                return Decision(False, f"source {item} is high ToS risk; use --allow-high-risk")
        return Decision(True)

    @property
    def allow_high_risk(self) -> bool:
        return self._allow_high_risk

    def is_personal_profile(self, url: str) -> bool:
        return _PERSONAL_PROFILE.search(url) is not None

    # -- data minimisation ------------------------------------------------

    def is_generic_email(self, email: str) -> bool:
        """True only when every part of the local part names a business mailbox."""
        address = email.strip()
        if not _EMAIL.fullmatch(address):
            return False
        local = address.partition("@")[0].casefold()
        parts = [p for p in re.split(r"[._+-]", local) if p]
        return bool(parts) and all(p in self._mailboxes for p in parts)

    def redact_personal_data(self, text: str) -> str:
        """Remove personal email addresses and phone numbers from free text."""
        text = _EMAIL.sub(
            lambda m: m.group() if self.is_generic_email(m.group()) else "[email removed]", text
        )
        return _PHONE.sub("[phone removed]", text)

    def sanitize_company(self, company: Company) -> Company:
        emails = [e.strip().lower() for e in company.emails if self.is_generic_email(e)]
        socials = {
            name: url for name, url in company.socials.items() if not _PERSONAL_PROFILE.search(url)
        }
        return company.model_copy(
            update={"emails": list(dict.fromkeys(emails)), "socials": socials}, deep=True
        )

    def sanitize_signal(self, signal: Signal) -> Signal:
        return signal.model_copy(update={"text": self.redact_personal_data(signal.text)}, deep=True)

    def sanitize_contact(self, contact: Contact) -> Contact:
        title = contact.title and self.redact_personal_data(contact.title)
        return contact.model_copy(update={"title": title}, deep=True)

    def may_keep_contact(self, contact: Contact) -> bool:
        """False for suppressed people and for names that carry an email or phone."""
        if _EMAIL.search(contact.name) or _PHONE.search(contact.name):
            return False
        return not self.do_not_contact.is_listed(domain=contact.company_domain, name=contact.name)
