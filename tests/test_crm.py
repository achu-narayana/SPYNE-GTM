"""CRM connectors. The Comp AI connector runs against a recorded-shape fake server."""

import json
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from spyne_gtm.core.compliance import ComplianceGuard
from spyne_gtm.core.config import AppConfig
from spyne_gtm.core.storage import Database
from spyne_gtm.crm.base import CrmCompany, CrmPolicy, CrmRefused, DealStage, GtmStage
from spyne_gtm.crm.compai import FIELDS, CompAiCrm, CrmError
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


class FakeCrm:
    """Mimics the parts of the Comp AI CRM v1.16.0 REST bridge used by the connector."""

    def __init__(self, *, fail: int | None = None) -> None:
        self.fields: list[dict[str, Any]] = [{"key": "account_type", "label": "Account type"}]
        self.companies: dict[str, dict[str, Any]] = {}
        self.deals: dict[str, dict[str, Any]] = {}
        self.activities: list[dict[str, Any]] = []
        self.calls: list[str] = []
        self.fail = fail

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/rest")
        self.calls.append(f"{request.method} {path}")
        assert request.headers["x-api-key"] == "crm_key"
        if self.fail:
            return httpx.Response(self.fail, json={"message": "nope", "data": {"stack": "secret"}})
        body: Any = json.loads(request.content) if request.content else {}
        method = request.method
        if (method, path) == ("GET", "/fields"):
            return httpx.Response(200, json=self.fields)
        if (method, path) == ("POST", "/fields"):
            key = body["label"].lower().replace(" ", "_")
            self.fields.append({"key": key, **body})
            return httpx.Response(200, json={"key": key})
        if (method, path) == ("POST", "/companies/search"):
            rows = [c for c in self.companies.values() if body.get("q", "") in c["domain"]]
            return httpx.Response(200, json={"rows": rows})
        if (method, path) == ("POST", "/companies"):
            cid = f"c{len(self.companies)}"
            self.companies[cid] = {"id": cid, "fields": {}, **body}
            return httpx.Response(200, json={"id": cid})
        if method == "PATCH" and path.startswith("/companies/"):
            company = self.companies[path.split("/")[2]]
            company["fields"].update(body["data"].pop("fields"))
            company.update(body["data"])
            return httpx.Response(200, json={"id": company["id"]})
        if (method, path) == ("POST", "/workspace/members/search"):
            return httpx.Response(
                200,
                json={
                    "rows": [
                        {"userId": "u-member", "role": "member"},
                        {"userId": "u-owner", "role": "owner"},
                    ]
                },
            )
        if (method, path) == ("POST", "/deals/search"):
            rows = [
                {"id": d["id"], "name": d["name"], "company": {"id": d["companyId"]}}
                for d in self.deals.values()
                if body.get("q", "") in d["name"]
            ]
            return httpx.Response(200, json={"rows": rows})
        if (method, path) == ("POST", "/deals"):
            did = f"d{len(self.deals)}"
            self.deals[did] = {"id": did, **body}
            return httpx.Response(200, json={"id": did})
        if method == "PATCH" and path.endswith("/stage"):
            self.deals[path.split("/")[2]]["stage"] = body["stage"]
            return httpx.Response(200, json={})
        if (method, path) == ("POST", "/activities"):
            self.activities.append(body)
            return httpx.Response(200, json={"id": f"a{len(self.activities)}"})
        return httpx.Response(404, json={"message": "unknown"})


def compai(database: Database, guard: ComplianceGuard, fake: FakeCrm) -> CompAiCrm:
    return CompAiCrm(
        "https://crm.invalid/rest",
        SecretStr("crm_key"),
        database,
        CrmPolicy(guard),
        requests_per_minute=60000,
        transport=httpx.MockTransport(fake),
    )


async def test_compai_full_cycle(database: Database, guard: ComplianceGuard) -> None:
    fake = FakeCrm()
    crm = compai(database, guard, fake)
    health = await crm.check()
    assert health.ok
    assert {f["key"] for f in fake.fields} >= {key for key, _ in FIELDS.values()}
    assert all(f.get("agentFilled") is False for f in fake.fields[1:])

    cid = await crm.upsert_company(COMPANY)
    again = await crm.upsert_company(COMPANY.model_copy(update={"stage": GtmStage.SENT}))
    assert cid == again
    assert len(fake.companies) == 1
    assert fake.companies[cid]["fields"]["gtm_stage"] == "sent"
    assert fake.companies[cid]["fields"]["icp_score"] == 82

    deal = await crm.upsert_deal(COMPANY.domain, "Photo audit", DealStage.QUALIFIED_TO_BUY)
    assert fake.deals[deal]["ownerId"] == "u-owner"
    await crm.upsert_deal(COMPANY.domain, "Photo audit", DealStage.DEMO_BOOKED)
    assert len(fake.deals) == 1
    assert fake.deals[deal]["stage"] == "DEMO_BOOKED"

    await crm.add_note(COMPANY.domain, "Reply", "Call jane.doe@gmail.com or +1 415 555 0100")
    await crm.create_task(COMPANY.domain, "Follow up", datetime(2026, 12, 3, tzinfo=UTC))
    note, task = fake.activities
    assert note["dealId"] == deal
    assert "gmail" not in note["body"]
    assert "555" not in note["body"]
    assert task["type"] == "TASK"
    assert not any("research" in c or "enrich" in c for c in fake.calls)
    await crm.aclose()


async def test_compai_finds_existing_company_after_restart(
    database: Database, guard: ComplianceGuard
) -> None:
    fake = FakeCrm()
    fake.companies["c9"] = {"id": "c9", "domain": "sunrise-motors.test", "fields": {}}
    crm = compai(database, guard, fake)
    assert await crm.upsert_company(COMPANY) == "c9"
    assert len(fake.companies) == 1
    await crm.aclose()


async def test_compai_errors_hide_server_details(
    database: Database, guard: ComplianceGuard
) -> None:
    crm = compai(database, guard, FakeCrm(fail=500))
    health = await crm.check()
    assert not health.ok
    assert "500" in health.detail
    assert "secret" not in health.detail
    with pytest.raises(CrmError):
        await crm.upsert_company(COMPANY)
    await crm.aclose()


async def test_note_before_company_is_refused(database: Database, guard: ComplianceGuard) -> None:
    crm = compai(database, guard, FakeCrm())
    with pytest.raises(CrmError, match="not been synced"):
        await crm.add_note("other.test", "x", "y")
    await crm.aclose()


@pytest.mark.parametrize("domain", ["realdealer.com", "localhost", "bad domain"])
async def test_demo_mode_refuses_real_domains(
    database: Database, guard: ComplianceGuard, domain: str
) -> None:
    fake = FakeCrm()
    crm = compai(database, guard, fake)
    local = LocalCrm(database, CrmPolicy(guard))
    with pytest.raises(CrmRefused):
        await crm.add_note(domain, "x", "y")
    with pytest.raises(CrmRefused):
        await local.add_note(domain, "x", "y")
    assert not any("activities" in c for c in fake.calls)
    await crm.aclose()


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


async def test_compai_reuses_deal_made_by_another_database(
    database: Database, guard: ComplianceGuard, config: AppConfig
) -> None:
    fake = FakeCrm()
    first = compai(database, guard, fake)
    await first.upsert_company(COMPANY)
    deal = await first.upsert_deal(COMPANY.domain, "Photo audit", DealStage.QUALIFIED_TO_BUY)
    await first.aclose()
    async with Database("sqlite+aiosqlite:///:memory:") as other_db:
        second = compai(other_db, guard, fake)
        await second.upsert_company(COMPANY)
        again = await second.upsert_deal(COMPANY.domain, "Photo audit", DealStage.DEMO_BOOKED)
        await second.aclose()
    assert again == deal
    assert len(fake.deals) == 1
    assert fake.deals[deal]["stage"] == "DEMO_BOOKED"
