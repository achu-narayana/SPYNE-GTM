from pathlib import Path

import pytest

from factories import company, contact, signal
from spyne_gtm.core.compliance import ComplianceGuard, StaticDoNotContact
from spyne_gtm.core.config import AppConfig
from spyne_gtm.core.models import SourceType


def _guard(
    config: AppConfig, *, allow_high_risk: bool = False, **settings: object
) -> ComplianceGuard:
    return ComplianceGuard(
        config.settings.compliance.model_copy(update=settings),
        config.sources,
        allow_high_risk=allow_high_risk,
    )


@pytest.mark.parametrize(
    "url",
    [
        "https://www.linkedin.com/company/acme",
        "https://uk.linkedin.com/jobs/view/1",
        "https://m.facebook.com/acme",
        "https://lnkd.in/abc",
    ],
)
def test_web_job_cannot_reach_high_risk_platform(config: AppConfig, url: str) -> None:
    assert not _guard(config).check(SourceType.WEB, url).allowed
    assert _guard(config, allow_high_risk=True).check(SourceType.WEB, url).allowed


def test_high_risk_query_needs_flag(config: AppConfig) -> None:
    decision = _guard(config).check(SourceType.LINKEDIN, "vehicle photographer")
    assert not decision.allowed
    assert "--allow-high-risk" in decision.reason


@pytest.mark.parametrize("source", [SourceType.TWITTER, SourceType.INSTAGRAM])
def test_disabled_source_stays_disabled_with_flag(config: AppConfig, source: SourceType) -> None:
    assert not _guard(config, allow_high_risk=True).check(source, "query").allowed


def test_low_and_medium_risk_allowed(config: AppConfig) -> None:
    guard = _guard(config)
    assert guard.check(SourceType.WEB, "https://example-motors.com").allowed
    assert guard.check(SourceType.REDDIT, "dealer photos").allowed
    assert guard.check(SourceType.SEARCH, "used car dealers Texas").allowed


def test_blocklist_and_allowlist(config: AppConfig) -> None:
    blocked = _guard(config, domain_blocklist=["bad.com"])
    assert not blocked.check(SourceType.WEB, "https://shop.bad.com/x").allowed
    assert blocked.check(SourceType.WEB, "https://notbad.com").allowed
    allowed = _guard(config, domain_allowlist=["good.com"])
    assert allowed.check(SourceType.WEB, "https://www.good.com").allowed
    assert not allowed.check(SourceType.WEB, "https://other.com").allowed


@pytest.mark.parametrize("target", ["linkedin.com/company/acme", "www.facebook.com", "x"])
def test_web_job_without_scheme_rejected(config: AppConfig, target: str) -> None:
    assert not _guard(config).check(SourceType.WEB, target).allowed


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:8000",
        "http://[::1]/",
        "https:///x",
        "http://127.0.0.1/",
        "http://192.168.1.1/admin",
        "http://169.254.169.254/latest",
        "http://0x7f.0.0.0x1/",
        "http://2130706433/",
        "http://printer.local/",
        "http://db.internal/",
    ],
)
def test_non_public_hosts_rejected(config: AppConfig, url: str) -> None:
    assert not _guard(config).check(SourceType.WEB, url).allowed


@pytest.mark.parametrize(
    ("email", "generic"),
    [
        ("sales@dealer.com", True),
        ("Internet.Sales@dealer.com", True),
        ("service-parts@dealer.com", True),
        ("jane.doe@dealer.com", False),
        ("jsmith@dealer.com", False),
        ("sales.john@dealer.com", False),
        ("john.smith@gmail.com", False),
        ("not-an-email", False),
    ],
)
def test_generic_email_detection(guard: ComplianceGuard, email: str, generic: bool) -> None:
    assert guard.is_generic_email(email) is generic


def test_sanitize_company(guard: ComplianceGuard) -> None:
    result = guard.sanitize_company(
        company(
            emails=["Sales@dealer.com", "sales@dealer.com", "jane@dealer.com"],
            socials={
                "linkedin": "https://linkedin.com/company/acme",
                "owner": "https://www.linkedin.com/in/jane",
            },
        )
    )
    assert result.emails == ["sales@dealer.com"]
    assert set(result.socials) == {"linkedin"}


def test_signal_text_redaction(guard: ComplianceGuard) -> None:
    text = (
        "Call me at (512) 555-0100 or +91 98765 43210, jane@x.com, info@x.com. "
        "We list 1,200 cars since 2026-11-29 for $25,000."
    )
    cleaned = guard.sanitize_signal(signal(text=text)).text
    assert "555-0100" not in cleaned
    assert "98765" not in cleaned
    assert "jane@x.com" not in cleaned
    assert "info@x.com" in cleaned
    assert "1,200 cars since 2026-11-29 for $25,000" in cleaned


def test_do_not_contact_list(tmp_path: Path) -> None:
    path = tmp_path / "dnc.txt"
    path.write_text("# suppressed\nblocked.com\nperson@x.com\nname: John  Roe\n", encoding="utf-8")
    dnc = StaticDoNotContact.from_file(path)
    assert dnc.is_listed(domain="www.blocked.com")
    assert dnc.is_listed(email="PERSON@x.com")
    assert dnc.is_listed(email="anyone@blocked.com")
    assert dnc.is_listed(name="john roe")
    assert not dnc.is_listed(domain="x.com", name="Jane Doe")


def test_missing_do_not_contact_file_fails(config: AppConfig, tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        _guard(config, do_not_contact_file=tmp_path / "absent.txt")


def test_contact_suppression(config: AppConfig) -> None:
    guard = ComplianceGuard(
        config.settings.compliance,
        config.sources,
        do_not_contact=StaticDoNotContact(["name:Jane Doe"]),
    )
    assert not guard.may_keep_contact(contact())
    assert guard.may_keep_contact(contact(name="Someone Else"))


def test_contact_free_text_is_filtered(guard: ComplianceGuard) -> None:
    cleaned = guard.sanitize_contact(contact(title="Manager, cell 512-555-0100, jd@gmail.com"))
    assert cleaned.title == "Manager, cell [phone removed], [email removed]"
    assert guard.sanitize_contact(contact(title=None)).title is None
    assert not guard.may_keep_contact(contact(name="jane@gmail.com"))
    assert not guard.may_keep_contact(contact(name="Jane +1 512 555 0100"))


@pytest.mark.parametrize(
    "target", ["http://[bad", "https://example.com:99999/", "https://example.com:abc/"]
)
def test_malformed_urls_are_refused_not_raised(guard: ComplianceGuard, target: str) -> None:
    decision = guard.check(SourceType.WEB, target)
    assert not decision.allowed
    assert "not a valid URL" in decision.reason
