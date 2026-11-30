"""Normalized schemas shared by every collector, extractor and pipeline.

Unknown values are ``None``. For detection flags such as ``has_360``, ``None``
means "not checked" and ``False`` means "checked, not detected", which is not
proof of absence.
"""

import hashlib
from collections.abc import Callable, Hashable, Iterable
from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Any, Self, TypeVar
from uuid import uuid4

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field

from spyne_gtm.core.urls import normalize_domain

T = TypeVar("T")


def utcnow() -> datetime:
    return datetime.now(UTC)


def content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _non_blank(value: str) -> str:
    value = value.strip()
    if not value:
        raise ValueError("must not be blank")
    return value


NonBlank = Annotated[str, AfterValidator(_non_blank)]
Domain = Annotated[str, AfterValidator(normalize_domain)]
Score = Annotated[float, Field(ge=0.0, le=1.0)]


class SourceType(StrEnum):
    WEB = "web"
    SEARCH = "search"
    GITHUB = "github"
    YOUTUBE = "youtube"
    REDDIT = "reddit"
    LINKEDIN = "linkedin"
    FACEBOOK = "facebook"
    TWITTER = "twitter"
    INSTAGRAM = "instagram"


class JobStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    BLOCKED = "blocked"
    SKIPPED = "skipped"


class CollectOutcome(StrEnum):
    OK = "ok"
    INCOMPLETE = "incomplete"
    BLOCKED = "blocked"
    RATE_LIMITED = "rate_limited"
    SKIPPED = "skipped"
    UNAVAILABLE = "unavailable"
    ERROR = "error"


class CompanyType(StrEnum):
    DEALER = "dealer"
    DEALER_GROUP = "dealer_group"
    MARKETPLACE = "marketplace"
    VENDOR = "vendor"


class SignalType(StrEnum):
    HIRING = "hiring"
    EXPANSION = "expansion"
    PAIN_POINT = "pain_point"
    COMPETITOR_MENTION = "competitor_mention"
    FUNDING = "funding"
    NEWS = "news"


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class Provenance(Record):
    """Where a piece of data came from."""

    source_url: NonBlank
    collector: NonBlank
    fetched_at: AwareDatetime = Field(default_factory=utcnow)


class FallbackStep(Record):
    """One attempt in a collector chain, with the reason it did or did not succeed."""

    collector: NonBlank
    outcome: CollectOutcome
    reason: str = ""
    duration_ms: Annotated[int, Field(ge=0)] = 0
    at: AwareDatetime = Field(default_factory=utcnow)


class ScrapeJob(Record):
    id: NonBlank = Field(default_factory=lambda: uuid4().hex)
    source_type: SourceType
    target: NonBlank
    params: dict[str, Any] = Field(default_factory=dict)
    status: JobStatus = JobStatus.PENDING
    attempts: Annotated[int, Field(ge=0)] = 0
    created_at: AwareDatetime = Field(default_factory=utcnow)
    updated_at: AwareDatetime = Field(default_factory=utcnow)
    last_error: str | None = None


class RawDocument(Record):
    url: NonBlank
    source: SourceType
    fetched_at: AwareDatetime = Field(default_factory=utcnow)
    title: str | None = None
    published_at: AwareDatetime | None = None  # as reported by the source, often unknown
    content_markdown: str
    html_hash: NonBlank
    status_code: Annotated[int, Field(ge=100, le=599)] | None = None
    collector_used: NonBlank
    fallback_trail: list[FallbackStep] = Field(default_factory=list)
    confidence: Score = 1.0
    job_id: str | None = None

    @property
    def date_unknown(self) -> bool:
        return self.published_at is None


class PageLink(Record):
    url: str
    text: str = ""


class NetworkResponse(Record):
    """A response seen while a page loaded. ``body`` is kept only for small JSON."""

    url: str
    status: int | None = None
    content_type: str = ""
    body: str | None = None


class FetchedPage(Record):
    """Everything extractors need from one page."""

    url: NonBlank
    final_url: NonBlank
    outcome: CollectOutcome
    reason: str = ""
    status_code: int | None = None
    html: str = ""
    markdown: str = ""
    links: list[PageLink] = Field(default_factory=list)
    network: list[NetworkResponse] = Field(default_factory=list)
    collector: NonBlank
    fetched_at: AwareDatetime = Field(default_factory=utcnow)
    depth: Annotated[int, Field(ge=0)] = 0
    from_cache: bool = False
    retry_after_seconds: Annotated[float, Field(ge=0)] | None = None
    fallback_trail: list[FallbackStep] = Field(default_factory=list)

    @property
    def provenance(self) -> Provenance:
        return Provenance(
            source_url=self.final_url, collector=self.collector, fetched_at=self.fetched_at
        )


class Location(Record):
    address: str | None = None
    city: str | None = None
    region: str | None = None
    postal_code: str | None = None
    country: str | None = None


class TechHit(Record):
    """A detected technology or vendor, with the evidence that matched."""

    name: NonBlank
    category: NonBlank
    evidence: NonBlank
    source_url: str | None = None


class PhotoAudit(Record):
    avg_photos_per_vdp: Annotated[float, Field(ge=0)] | None = None
    has_360: bool | None = None
    has_video: bool | None = None
    sample_vdp_urls: list[str] = Field(default_factory=list)
    #: Addresses of vehicle photos seen on the sampled pages (a few per page, at most 12).
    sample_photo_urls: list[str] = Field(default_factory=list, max_length=12)
    vdps_sampled: Annotated[int, Field(ge=0)] | None = None
    vdps_with_photos: Annotated[int, Field(ge=0)] | None = None
    median_image_width: Annotated[int, Field(ge=0)] | None = None
    median_image_height: Annotated[int, Field(ge=0)] | None = None

    def merged_with(self, newer: "PhotoAudit") -> "PhotoAudit":
        """Fields the newer audit measured replace older ones; the rest are kept."""
        update = {
            name: value
            for name in type(newer).model_fields
            if (value := getattr(newer, name)) is not None and value != []
        }
        return self.model_copy(update=update, deep=True)


def _union(old: Iterable[T], new: Iterable[T], key: Callable[[T], Hashable]) -> list[T]:
    """Order-preserving union; a newer item replaces an older one with the same key."""
    merged = {key(item): item for item in old}
    merged.update({key(item): item for item in new})
    return list(merged.values())


class Company(Record):
    name: NonBlank
    domain: Domain
    type: CompanyType | None = None
    locations: list[Location] = Field(default_factory=list)
    phone: str | None = None
    emails: list[str] = Field(default_factory=list)
    socials: dict[str, str] = Field(default_factory=dict)
    tech_stack: list[TechHit] = Field(default_factory=list)
    inventory_count: Annotated[int, Field(ge=0)] | None = None
    inventory_urls: list[str] = Field(default_factory=list)
    careers_url: str | None = None
    team_page_url: str | None = None
    photo_audit: PhotoAudit | None = None
    sources: Annotated[list[Provenance], Field(min_length=1)]
    confidence: Score

    def merged_with(self, newer: Self) -> Self:
        """Combine two observations of one company without erasing known data."""
        if newer.domain != self.domain:
            raise ValueError("cannot merge companies with different domains")
        photo_audit = self.photo_audit
        if newer.photo_audit is not None:
            photo_audit = (
                newer.photo_audit
                if photo_audit is None
                else photo_audit.merged_with(newer.photo_audit)
            )
        update: dict[str, Any] = {
            "name": newer.name,
            "locations": _union(
                self.locations, newer.locations, lambda item: item.model_dump_json().casefold()
            ),
            "emails": _union(self.emails, newer.emails, str.casefold),
            "socials": {**self.socials, **newer.socials},
            "tech_stack": _union(
                self.tech_stack,
                newer.tech_stack,
                lambda hit: (hit.name.casefold(), hit.category.casefold()),
            ),
            "inventory_urls": _union(self.inventory_urls, newer.inventory_urls, str),
            "sources": _union(
                self.sources, newer.sources, lambda src: (src.source_url, src.collector)
            ),
            "photo_audit": photo_audit,
            "confidence": max(self.confidence, newer.confidence),
        }
        for name in ("type", "phone", "inventory_count", "careers_url", "team_page_url"):
            if (value := getattr(newer, name)) is not None:
                update[name] = value
        return self.model_copy(update=update, deep=True)


class Contact(Record):
    """Public business information about a person. No email or phone fields by design."""

    name: NonBlank
    title: str | None = None
    company_domain: Domain
    profile_url: str | None = None
    source: SourceType
    provenance: Provenance
    confidence: Score

    @property
    def key(self) -> str:
        return content_hash(f"{self.company_domain}\n{' '.join(self.name.split()).casefold()}")


class Signal(Record):
    company_domain: Domain | None = None
    company_name: str | None = None
    type: SignalType
    text: NonBlank
    url: NonBlank
    source: SourceType
    detected_at: AwareDatetime = Field(default_factory=utcnow)
    published_at: AwareDatetime | None = None
    strength: Score
    confidence: Score
    provenance: Provenance

    @property
    def date_unknown(self) -> bool:
        return self.published_at is None

    @property
    def key(self) -> str:
        text = " ".join(self.text.split()).casefold()
        return content_hash(f"{self.type}\n{self.url}\n{self.company_domain or ''}\n{text}")
