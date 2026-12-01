"""Connector for the open-source Comp AI CRM (github.com/trycompai/crm), tested on v1.16.0.

It uses the CRM's REST bridge (``/rest``) with an API key in the ``x-api-key`` header.
Only companies, deals, notes and tasks are written. The CRM's own research agent and
enrichment are never called: ``/companies/{id}/research`` and ``/enrich`` are not used.
"""

import asyncio
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any

import httpx
from pydantic import SecretStr
from sqlalchemy import Float, String
from sqlalchemy.orm import Mapped, mapped_column

from spyne_gtm.core.http import tls
from spyne_gtm.core.log import get_logger
from spyne_gtm.core.storage import Base, Database
from spyne_gtm.crm.base import CrmCompany, CrmHealth, CrmPolicy, DealStage

log = get_logger(__name__)

#: Custom company fields this connector creates on first use: label -> (key, type).
FIELDS: dict[str, tuple[str, str]] = {
    "ICP score": ("icp_score", "NUMBER"),
    "ICP tier": ("icp_tier", "TEXT"),
    "GTM stage": ("gtm_stage", "TEXT"),
    "Data source": ("data_source", "TEXT"),
}


class CrmError(Exception):
    """The CRM refused or failed a request."""


class CrmLinkRow(Base):
    """CRM record ids for our domains, so updates hit the same record."""

    __tablename__ = "crm_links"
    key: Mapped[str] = mapped_column(String(300), primary_key=True)
    crm_id: Mapped[str] = mapped_column(String(64))
    updated_at: Mapped[float] = mapped_column(Float)


class CompAiCrm:
    name = "compai"

    def __init__(
        self,
        base_url: str,
        api_key: SecretStr,
        database: Database,
        policy: CrmPolicy,
        *,
        requests_per_minute: int = 50,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._client = httpx.AsyncClient(
            verify=tls(),
            base_url=base_url.rstrip("/"),
            headers={"x-api-key": api_key.get_secret_value()},
            timeout=30.0,
            transport=transport,
            follow_redirects=False,
        )
        self._db = database
        self._policy = policy
        self._gap = 60.0 / requests_per_minute
        self._clock = clock
        self._last = -1e9
        self._lock = asyncio.Lock()
        self._fields_ready = False
        self._owner_id: str | None = None

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _call(self, method: str, path: str, json: Any = None) -> Any:
        async with self._lock:
            wait = self._last + self._gap - self._clock()
            if wait > 0:
                await asyncio.sleep(wait)
            self._last = self._clock()
        try:
            response = await self._client.request(method, path, json=json)
        except httpx.HTTPError as exc:
            raise CrmError(f"{method} {path}: {type(exc).__name__}") from None
        if response.status_code >= 400:
            # The CRM's error bodies include stack traces; keep only the message.
            try:
                message = str(response.json().get("message", ""))[:200]
            except ValueError:
                message = ""
            raise CrmError(f"{method} {path}: HTTP {response.status_code} {message}".strip())
        return response.json() if response.content else None

    # -- links ----------------------------------------------------------

    async def _link(self, key: str) -> str | None:
        async with self._db.read() as session:
            row = await session.get(CrmLinkRow, key)
        return None if row is None else row.crm_id

    async def _save_link(self, key: str, crm_id: str) -> None:
        async with self._db.write() as session:
            await session.merge(CrmLinkRow(key=key, crm_id=crm_id, updated_at=time.time()))

    # -- setup ----------------------------------------------------------

    async def check(self) -> CrmHealth:
        try:
            await self._call("POST", "/companies/search", {"pageSize": 1})
            await self.ensure_fields()
        except CrmError as exc:
            return CrmHealth(ok=False, name=self.name, detail=str(exc))
        return CrmHealth(ok=True, name=self.name, detail="API key accepted; custom fields ready")

    async def ensure_fields(self) -> None:
        if self._fields_ready:
            return
        existing = await self._call("GET", "/fields?entity=COMPANY")
        keys = _field_keys(existing)
        for label, (key, kind) in FIELDS.items():
            if key in keys:
                continue
            created = await self._call(
                "POST",
                "/fields",
                {
                    "entity": "COMPANY",
                    "label": label,
                    "type": kind,
                    # The CRM's own agent must not overwrite our values.
                    "agentFilled": False,
                    "showOnTable": True,
                },
            )
            if created.get("key") != key:
                raise CrmError(f"field {label!r} was created with key {created.get('key')!r}")
        self._fields_ready = True

    async def _owner(self) -> str:
        if self._owner_id is None:
            rows = (await self._call("POST", "/workspace/members/search", {}))["rows"]
            owners = [r for r in rows if r.get("role") == "owner"] or rows
            if not owners:
                raise CrmError("the CRM workspace has no members to own deals")
            self._owner_id = str(owners[0]["userId"])
        return self._owner_id

    # -- records --------------------------------------------------------

    async def _company_id(self, domain: str) -> str:
        crm_id = await self._link(f"company:{domain}")
        if crm_id is None:
            raise CrmError(f"{domain} has not been synced as a company yet")
        return crm_id

    async def upsert_company(self, company: CrmCompany) -> str:
        domain = self._policy.domain(company.domain)
        await self.ensure_fields()
        key = f"company:{domain}"
        crm_id = await self._link(key)
        if crm_id is None:
            found = await self._call("POST", "/companies/search", {"q": domain, "pageSize": 5})
            matches = [r for r in found["rows"] if r.get("domain") == domain]
            if matches:
                crm_id = str(matches[0]["id"])
            else:
                name = self._policy.text(company.name, 200)
                created = await self._call("POST", "/companies", {"name": name, "domain": domain})
                crm_id = str(created["id"])
            await self._save_link(key, crm_id)
        fields: dict[str, str | int | None] = {
            "icp_score": company.icp_score,
            "icp_tier": company.icp_tier,
            "gtm_stage": company.stage.value,
            "data_source": company.data_source,
        }
        await self._call(
            "PATCH",
            f"/companies/{crm_id}",
            {"data": {"name": self._policy.text(company.name, 200), "fields": fields}},
        )
        return crm_id

    async def upsert_deal(self, domain: str, title: str, stage: DealStage) -> str:
        domain = self._policy.domain(domain)
        key = f"deal:{domain}"
        crm_id = await self._link(key)
        if crm_id is None:
            # A deal made by an earlier run (or another database) is reused, not duplicated.
            company_id = await self._company_id(domain)
            found = await self._call(
                "POST", "/deals/search", {"q": self._policy.text(title, 200), "pageSize": 25}
            )
            for row in found.get("rows", []):
                if (row.get("company") or {}).get("id") == company_id:
                    crm_id = str(row["id"])
                    await self._save_link(key, crm_id)
                    break
        if crm_id is None:
            created = await self._call(
                "POST",
                "/deals",
                {
                    "name": self._policy.text(title, 200),
                    "companyId": await self._company_id(domain),
                    "ownerId": await self._owner(),
                    "stage": stage.value,
                },
            )
            crm_id = str(created["id"])
            await self._save_link(key, crm_id)
        else:
            await self._call("PATCH", f"/deals/{crm_id}/stage", {"stage": stage.value})
        return crm_id

    async def _activity(self, domain: str, payload: dict[str, Any]) -> str:
        domain = self._policy.domain(domain)
        payload["companyId"] = await self._company_id(domain)
        if (deal_id := await self._link(f"deal:{domain}")) is not None:
            payload["dealId"] = deal_id
        created = await self._call("POST", "/activities", payload)
        return str(created["id"])

    async def add_note(self, domain: str, subject: str, body: str) -> str:
        return await self._activity(
            domain,
            {
                "type": "NOTE",
                "subject": self._policy.text(subject, 200),
                "body": self._policy.text(body, 4000),
            },
        )

    async def create_task(self, domain: str, subject: str, due_at: datetime) -> str:
        return await self._activity(
            domain,
            {
                "type": "TASK",
                "subject": self._policy.text(subject, 200),
                "dueAt": due_at.isoformat(),
            },
        )


def _field_keys(payload: Any) -> set[str]:
    rows = payload.get("rows", payload) if isinstance(payload, dict) else payload
    return {str(row["key"]) for row in rows or [] if isinstance(row, dict) and "key" in row}
