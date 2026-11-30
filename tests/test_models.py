from datetime import datetime

import pytest
from pydantic import ValidationError

from factories import company, contact, document, provenance, signal
from spyne_gtm.core.models import (
    CollectOutcome,
    Company,
    FallbackStep,
    JobStatus,
    PhotoAudit,
    ScrapeJob,
    SourceType,
    TechHit,
)


def test_job_defaults() -> None:
    first = ScrapeJob(source_type=SourceType.WEB, target="https://example.com")
    second = ScrapeJob(source_type=SourceType.WEB, target="https://example.com")
    assert first.status is JobStatus.PENDING
    assert first.attempts == 0
    assert first.id != second.id
    assert first.created_at.tzinfo is not None


def test_json_round_trip() -> None:
    original = document(
        fallback_trail=[FallbackStep(collector="crawl4ai", outcome=CollectOutcome.INCOMPLETE)]
    )
    assert type(original).model_validate_json(original.model_dump_json()) == original
    full = company(photo_audit=PhotoAudit(has_360=False))
    assert Company.model_validate_json(full.model_dump_json()) == full


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://WWW.Example-Motors.com/used?x=1", "example-motors.com"),
        ("shop.example.co.uk:443", "shop.example.co.uk"),
        ("example.com.", "example.com"),
    ],
)
def test_company_domain_is_normalized(raw: str, expected: str) -> None:
    assert company(domain=raw).domain == expected


@pytest.mark.parametrize("raw", ["", "localhost", "not a domain", "https:///path"])
def test_invalid_domain_rejected(raw: str) -> None:
    with pytest.raises(ValidationError):
        company(domain=raw)


@pytest.mark.parametrize(
    "overrides",
    [
        {"confidence": 1.5},
        {"confidence": -0.1},
        {"sources": []},
        {"name": "   "},
        {"inventory_count": -1},
        {"unexpected": "field"},
        {"type": "bank"},
    ],
)
def test_company_validation(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        company(**overrides)


def test_assignment_is_validated() -> None:
    item = company()
    with pytest.raises(ValidationError):
        item.confidence = 2


def test_naive_timestamps_rejected() -> None:
    with pytest.raises(ValidationError):
        signal(detected_at=datetime(2026, 1, 1))


def test_contact_has_no_private_fields() -> None:
    with pytest.raises(ValidationError):
        contact(email="jane@example-motors.com")


def test_unknown_values_stay_none() -> None:
    item = company()
    assert item.inventory_count is None
    assert item.photo_audit is None
    assert PhotoAudit().has_360 is None
    assert signal().date_unknown


def test_keys_ignore_spacing_and_case() -> None:
    assert contact(name="Jane  DOE").key == contact().key
    assert signal(text="our PHOTO turnaround   takes a week").key == signal().key
    assert signal(text="something else").key != signal().key


def test_merge_keeps_known_values() -> None:
    old = company(
        phone="+1 512 555 0100",
        inventory_count=120,
        emails=["sales@example-motors.com"],
        socials={"facebook": "https://facebook.com/old"},
        tech_stack=[TechHit(name="VendorX", category="photo", evidence="a.js")],
        photo_audit=PhotoAudit(avg_photos_per_vdp=12, has_360=True, sample_vdp_urls=["u1"]),
        confidence=0.9,
    )
    new = company(
        name="Example Motors LLC",
        emails=["SALES@example-motors.com", "info@example-motors.com"],
        socials={"youtube": "https://youtube.com/@new"},
        tech_stack=[TechHit(name="vendorx", category="photo", evidence="b.js")],
        photo_audit=PhotoAudit(has_360=False),
        sources=[provenance("https://example-motors.com/about")],
        confidence=0.3,
    )
    merged = old.merged_with(new)
    assert merged.name == "Example Motors LLC"
    assert merged.phone == "+1 512 555 0100"
    assert merged.inventory_count == 120
    assert len(merged.emails) == 2
    assert set(merged.socials) == {"facebook", "youtube"}
    assert [hit.evidence for hit in merged.tech_stack] == ["b.js"]
    assert merged.photo_audit == PhotoAudit(
        avg_photos_per_vdp=12, has_360=False, sample_vdp_urls=["u1"]
    )
    assert len(merged.sources) == 2
    assert merged.confidence == 0.9
    assert old.name == "Example Motors"  # inputs are not mutated


def test_merge_rejects_other_domain() -> None:
    with pytest.raises(ValueError, match="different domains"):
        company().merged_with(company(domain="other.com"))
