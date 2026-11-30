"""Evidence: short, typed facts about a company, each with its source.

The writer agent sees only evidence, never raw page text. Every claim in a draft must point
at an evidence id, so facts can be checked by code.
"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from spyne_gtm.core.models import Company, Signal, SignalType
from spyne_gtm.core.urls import domain_matches, normalize_domain
from spyne_gtm.sales.sanitize import clean_text, injection_flags

Kind = Literal[
    "photos_per_vehicle",
    "has_360",
    "has_video",
    "image_width",
    "inventory_count",
    "photo_vendor",
    "platform",
    "hiring",
    "expansion",
    "pain_point",
    "location",
    "company_type",
]


class Evidence(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: Annotated[str, Field(pattern=r"^E\d{1,3}$")]
    kind: Kind
    #: A plain sentence suitable for showing to a person or a model.
    fact: Annotated[str, Field(max_length=240)]
    #: The measured value, as text, so numbers in drafts can be checked against it.
    value: Annotated[str, Field(max_length=120)]
    source_url: str
    #: Set when the underlying text looked like it was talking to an AI.
    flags: list[str] = Field(default_factory=list)


def _on_domain(url: str, domain: str) -> bool:
    try:
        return domain_matches(normalize_domain(url), domain)
    except ValueError:
        return False


def build_evidence(company: Company, signals: list[Signal]) -> list[Evidence]:
    """Facts measured on the company's own site plus signals about it.

    Facts whose source is outside the company's domain are dropped, except signals, whose
    source is the page they were found on.
    """
    items: list[Evidence] = []
    source = company.sources[0].source_url

    def add(
        kind: Kind, fact: str, value: object, url: str = source, flags: list[str] | None = None
    ) -> None:
        items.append(
            Evidence(
                id=f"E{len(items) + 1}",
                kind=kind,
                fact=clean_text(fact, limit=240),
                value=clean_text(str(value), limit=120),
                source_url=url,
                flags=flags or [],
            )
        )

    audit = company.photo_audit
    audit_url = source
    if audit is not None and audit.sample_vdp_urls:
        audit_url = audit.sample_vdp_urls[0]
    if not _on_domain(audit_url, company.domain):
        audit = None
    if audit is not None:
        if audit.avg_photos_per_vdp is not None:
            pages = audit.vdps_sampled
            sampled = ""
            if pages:
                sampled = f" across {pages} sampled vehicle page{'s' if pages != 1 else ''}"
            add(
                "photos_per_vehicle",
                f"Vehicle pages show {audit.avg_photos_per_vdp:g} photos on average{sampled}.",
                f"{audit.avg_photos_per_vdp:g}",
                audit_url,
            )
        if audit.has_360 is not None:
            add(
                "has_360",
                "A 360-degree view was "
                + ("found" if audit.has_360 else "not detected")
                + " on vehicle pages.",
                "yes" if audit.has_360 else "no",
                audit_url,
            )
        if audit.has_video is not None:
            add(
                "has_video",
                "Vehicle video was "
                + ("found" if audit.has_video else "not detected")
                + " on vehicle pages.",
                "yes" if audit.has_video else "no",
                audit_url,
            )
        if audit.median_image_width is not None:
            add(
                "image_width",
                f"Typical vehicle photo width is {audit.median_image_width} pixels.",
                audit.median_image_width,
                audit_url,
            )
    if company.inventory_count is not None:
        add(
            "inventory_count",
            f"The site lists about {company.inventory_count} vehicles.",
            company.inventory_count,
        )
    for hit in company.tech_stack:
        if hit.category in {"photo_vendor", "spin_360"}:
            add("photo_vendor", f"Uses {hit.name} for vehicle imagery.", hit.name)
        elif hit.category == "dealer_platform":
            add("platform", f"Website runs on {hit.name}.", hit.name)
    if company.type is not None:
        add(
            "company_type",
            f"Company type: {company.type.value.replace('_', ' ')}.",
            company.type.value,
        )
    for location in company.locations[:1]:
        parts = [p for p in (location.city, location.region, location.country) if p]
        if parts:
            add("location", "Located in " + ", ".join(parts) + ".", location.country or "")
    kinds: dict[SignalType, Kind] = {
        SignalType.HIRING: "hiring",
        SignalType.EXPANSION: "expansion",
        SignalType.PAIN_POINT: "pain_point",
    }
    for signal in signals:
        kind = kinds.get(signal.type)
        if kind is None or signal.company_domain != company.domain:
            continue
        text = clean_text(signal.text, limit=160)
        add(
            kind,
            f"{kind.replace('_', ' ').capitalize()} signal: {text}",
            text,
            signal.url,
            injection_flags(signal.text),
        )
    return items


def company_flags(company: Company) -> list[str]:
    """Injection flags on free text the company controls (currently its name)."""
    return injection_flags(company.name)
