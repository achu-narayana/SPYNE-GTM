"""CRM kept in the project database. Used when no hosted CRM is configured."""

import json
from datetime import datetime
from uuid import uuid4

from sqlalchemy import Float, String, Text, select
from sqlalchemy.orm import Mapped, mapped_column

from spyne_gtm.core.models import utcnow
from spyne_gtm.core.storage import Base, Database
from spyne_gtm.crm.base import CrmCompany, CrmHealth, CrmPolicy, DealStage


class LocalCrmCompanyRow(Base):
    __tablename__ = "crm_local_companies"
    domain: Mapped[str] = mapped_column(String(255), primary_key=True)
    updated_at: Mapped[float] = mapped_column(Float)
    payload: Mapped[str] = mapped_column(Text)


class LocalCrmItemRow(Base):
    """Deals, notes and tasks."""

    __tablename__ = "crm_local_items"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    domain: Mapped[str] = mapped_column(String(255), index=True)
    kind: Mapped[str] = mapped_column(String(16), index=True)
    created_at: Mapped[float] = mapped_column(Float)
    payload: Mapped[str] = mapped_column(Text)


class LocalCrm:
    name = "local"

    def __init__(self, database: Database, policy: CrmPolicy) -> None:
        self._db = database
        self._policy = policy

    async def check(self) -> CrmHealth:
        return CrmHealth(ok=True, name=self.name, detail="records kept in the project database")

    async def upsert_company(self, company: CrmCompany) -> str:
        domain = self._policy.domain(company.domain)
        async with self._db.write() as session:
            await session.merge(
                LocalCrmCompanyRow(
                    domain=domain,
                    updated_at=utcnow().timestamp(),
                    payload=company.model_dump_json(),
                )
            )
        return domain

    async def _add(self, domain: str, kind: str, payload: dict[str, str]) -> str:
        item_id = uuid4().hex
        async with self._db.write() as session:
            session.add(
                LocalCrmItemRow(
                    id=item_id,
                    domain=self._policy.domain(domain),
                    kind=kind,
                    created_at=utcnow().timestamp(),
                    payload=json.dumps(payload),
                )
            )
        return item_id

    async def upsert_deal(self, domain: str, title: str, stage: DealStage) -> str:
        domain = self._policy.domain(domain)
        async with self._db.write() as session:
            existing = (
                await session.execute(
                    select(LocalCrmItemRow).where(
                        LocalCrmItemRow.domain == domain, LocalCrmItemRow.kind == "deal"
                    )
                )
            ).scalar_one_or_none()
            payload = json.dumps({"title": self._policy.text(title, 200), "stage": stage.value})
            if existing is not None:
                existing.payload = payload
                return existing.id
        return await self._add(domain, "deal", json.loads(payload))

    async def add_note(self, domain: str, subject: str, body: str) -> str:
        return await self._add(
            domain,
            "note",
            {"subject": self._policy.text(subject, 200), "body": self._policy.text(body, 4000)},
        )

    async def create_task(self, domain: str, subject: str, due_at: datetime) -> str:
        return await self._add(
            domain,
            "task",
            {"subject": self._policy.text(subject, 200), "due_at": due_at.isoformat()},
        )

    async def items(self, domain: str) -> list[tuple[str, dict[str, str]]]:
        async with self._db.read() as session:
            rows = (
                await session.execute(
                    select(LocalCrmItemRow)
                    .where(LocalCrmItemRow.domain == domain)
                    .order_by(LocalCrmItemRow.created_at)
                )
            ).scalars()
            return [(row.kind, json.loads(row.payload)) for row in rows]

    async def company(self, domain: str) -> CrmCompany | None:
        async with self._db.read() as session:
            row = await session.get(LocalCrmCompanyRow, domain)
        return None if row is None else CrmCompany.model_validate_json(row.payload)
