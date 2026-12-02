"""The built-in local CRM and the demo rules every CRM call follows."""

import pytest

from spyne_gtm.core.compliance import ComplianceGuard
from spyne_gtm.core.storage import Database
from spyne_gtm.crm.base import CrmCompany, CrmPolicy, CrmRefused, DealStage, GtmStage
from spyne_gtm.crm.local import LocalCrm
from spyne_gtm.sales.demo import is_reserved_domain

COMPANY = CrmCompany(
    domain="https://www.Sunrise-Motors.test/",
    name="Sunrise Motors",
    stage=GtmStage.SCORED,
    icp_score=82,
    icp_tier="A",
)


@pytest.mark.parametrize(
    ("domain", "reserved"),
    [
        ("sunrise.test", True),
        ("www.example.com", True),
        ("shop.example.org", True),
        ("a.invalid", True),
        ("dealer.example", True),
        ("example.com.evil.com", False),
        ("notexample.com", False),
        ("realdealer.com", False),
        ("localhost", False),
        ("", False),
    ],
)
def test_reserved_domains(domain: str, reserved: bool) -> None:
    assert is_reserved_domain(domain) is reserved


def test_company_domain_is_normalised() -> None:
    assert COMPANY.domain == "sunrise-motors.test"


@pytest.mark.parametrize("domain", ["realdealer.com", "localhost", "bad domain"])
async def test_demo_mode_refuses_real_domains(
    database: Database, guard: ComplianceGuard, domain: str
) -> None:
    local = LocalCrm(database, CrmPolicy(guard))
    with pytest.raises(CrmRefused):
        await local.add_note(domain, "x", "y")


async def test_local_crm(database: Database, guard: ComplianceGuard) -> None:
    crm = LocalCrm(database, CrmPolicy(guard))
    assert (await crm.check()).ok
    domain = await crm.upsert_company(COMPANY)
    await crm.upsert_deal(domain, "Photo audit", DealStage.QUALIFIED_TO_BUY)
    await crm.upsert_deal(domain, "Photo audit", DealStage.CLOSED_LOST)
    await crm.add_note(domain, "Reply", "write to owner@yahoo.com")
    kinds = await crm.items(domain)
    assert [k for k, _ in kinds] == ["deal", "note"]
    assert kinds[0][1]["stage"] == "CLOSED_LOST"
    assert "yahoo" not in kinds[1][1]["body"]
    assert (await crm.company(domain)) == COMPANY
