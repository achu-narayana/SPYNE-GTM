"""Lead state: one row per company in the GTM pipeline, beside the scraped records."""

import json
from collections.abc import Iterator
from pathlib import Path

from pydantic import ValidationError
from sqlalchemy import Float, Integer, String, Text, select
from sqlalchemy.orm import Mapped, mapped_column

from spyne_gtm.core.models import Company, Signal, utcnow
from spyne_gtm.core.storage import Base, CompanyRow, Database, Storage
from spyne_gtm.crm.base import GtmStage
from spyne_gtm.sales.evidence import Evidence, build_evidence, company_flags
from spyne_gtm.sales.scoring import IcpScore, ScoringRules, score_company


class LeadRow(Base):
    __tablename__ = "leads"
    domain: Mapped[str] = mapped_column(String(255), primary_key=True)
    stage: Mapped[str] = mapped_column(String(32), index=True)
    tier: Mapped[str | None] = mapped_column(String(1), index=True, nullable=True)
    score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_at: Mapped[float] = mapped_column(Float)
    score_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    evidence_json: Mapped[str | None] = mapped_column(Text, nullable=True)


class LeadFileError(Exception):
    pass


def read_lead_file(path: Path) -> Iterator[tuple[Company, list[Signal]]]:
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
            yield (
                Company.model_validate(row["company"]),
                [Signal.model_validate(s) for s in row.get("signals", [])],
            )
        except (ValueError, KeyError, ValidationError) as exc:
            raise LeadFileError(f"{path.name} line {number}: {exc}") from None


class LeadStore:
    def __init__(self, database: Database, storage: Storage) -> None:
        self._db = database
        self._storage = storage

    async def load(self, path: Path) -> int:
        """Save companies and signals through the compliance rules; add new leads."""
        count = 0
        for company, signals in read_lead_file(path):
            saved = await self._storage.save_company(company)
            for item in signals:
                await self._storage.save_signal(item)
            async with self._db.write() as session:
                if await session.get(LeadRow, saved.domain) is None:
                    session.add(
                        LeadRow(
                            domain=saved.domain,
                            stage=GtmStage.NEW.value,
                            updated_at=utcnow().timestamp(),
                        )
                    )
            count += 1
        return count

    async def adopt_companies(self) -> int:
        """Add a lead for every stored company that has none (found by search or audits)."""
        async with self._db.read() as session:
            stored = set((await session.execute(select(CompanyRow.domain))).scalars())
            existing = set((await session.execute(select(LeadRow.domain))).scalars())
        new = sorted(stored - existing)
        async with self._db.write() as session:
            for domain in new:
                session.add(
                    LeadRow(
                        domain=domain, stage=GtmStage.NEW.value, updated_at=utcnow().timestamp()
                    )
                )
        return len(new)

    async def score_all(self, rules: ScoringRules) -> list[IcpScore]:
        results = []
        for domain in await self.domains():
            company = await self._storage.get_company(domain)
            if company is None:
                continue
            evidence = build_evidence(company, await self._storage.list_signals(domain))
            result = score_company(domain, evidence, rules, flags=company_flags(company))
            await self._save_score(result, evidence)
            results.append(result)
        return results

    async def _save_score(self, result: IcpScore, evidence: list[Evidence]) -> None:
        stage = GtmStage.DISQUALIFIED if result.disqualified else GtmStage.SCORED
        async with self._db.write() as session:
            row = await session.get(LeadRow, result.domain)
            if row is None:
                return
            row.score, row.tier = result.score, result.tier
            row.score_json = result.model_dump_json()
            row.evidence_json = json.dumps([e.model_dump() for e in evidence])
            # Scoring never moves a lead that is already further along.
            if row.stage in {GtmStage.NEW, GtmStage.SCORED, GtmStage.DISQUALIFIED}:
                row.stage = stage.value
            row.updated_at = utcnow().timestamp()

    async def domains(self) -> list[str]:
        async with self._db.read() as session:
            return list(
                (await session.execute(select(LeadRow.domain).order_by(LeadRow.domain))).scalars()
            )

    async def all_leads(self, *, stage: GtmStage | None = None) -> list[LeadRow]:
        query = select(LeadRow).order_by(LeadRow.score.desc().nulls_last(), LeadRow.domain)
        if stage is not None:
            query = query.where(LeadRow.stage == stage.value)
        async with self._db.read() as session:
            return list((await session.execute(query)).scalars())

    async def get(self, domain: str) -> LeadRow | None:
        async with self._db.read() as session:
            return await session.get(LeadRow, domain)

    async def evidence(self, domain: str) -> list[Evidence]:
        return self.evidence_of(await self.get(domain))

    async def score(self, domain: str) -> IcpScore | None:
        return self.score_of(await self.get(domain))

    @staticmethod
    def evidence_of(row: LeadRow | None) -> list[Evidence]:
        """Evidence stored on a lead row (no query; for pages that list every lead)."""
        if row is None or row.evidence_json is None:
            return []
        return [Evidence.model_validate(e) for e in json.loads(row.evidence_json)]

    @staticmethod
    def score_of(row: LeadRow | None) -> IcpScore | None:
        if row is None or row.score_json is None:
            return None
        return IcpScore.model_validate_json(row.score_json)

    async def set_stage(self, domain: str, stage: GtmStage) -> None:
        async with self._db.write() as session:
            row = await session.get(LeadRow, domain)
            if row is not None:
                row.stage = stage.value
                row.updated_at = utcnow().timestamp()
