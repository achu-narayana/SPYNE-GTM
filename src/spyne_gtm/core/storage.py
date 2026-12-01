"""Persistence through SQLAlchemy: SQLite by default, Postgres with ``asyncpg``.

Each row holds the full record as JSON plus the columns needed to query it.
Writes are serialized inside one process. Running several writer processes
against one database can lose merged company fields.
"""

import asyncio
import csv
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import BaseModel
from sqlalchemy import Float, String, Text, delete, event, select
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from spyne_gtm.core.compliance import ComplianceGuard
from spyne_gtm.core.config import RetentionDays
from spyne_gtm.core.models import (
    Company,
    Contact,
    JobStatus,
    RawDocument,
    ScrapeJob,
    Signal,
    content_hash,
    utcnow,
)
from spyne_gtm.core.urls import normalize_domain


class Base(DeclarativeBase):
    pass


class JobRow(Base):
    __tablename__ = "jobs"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), index=True)
    created_at: Mapped[float] = mapped_column(Float, index=True)
    updated_at: Mapped[float] = mapped_column(Float, index=True)
    payload: Mapped[str] = mapped_column(Text)


class DocumentRow(Base):
    __tablename__ = "documents"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    url: Mapped[str] = mapped_column(Text)
    url_hash: Mapped[str] = mapped_column(String(64), index=True)
    fetched_at: Mapped[float] = mapped_column(Float, index=True)
    payload: Mapped[str] = mapped_column(Text)


class CompanyRow(Base):
    __tablename__ = "companies"
    domain: Mapped[str] = mapped_column(String(255), primary_key=True)
    updated_at: Mapped[float] = mapped_column(Float, index=True)
    payload: Mapped[str] = mapped_column(Text)


class ContactRow(Base):
    __tablename__ = "contacts"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    company_domain: Mapped[str] = mapped_column(String(255), index=True)
    updated_at: Mapped[float] = mapped_column(Float, index=True)
    payload: Mapped[str] = mapped_column(Text)


class SignalRow(Base):
    __tablename__ = "signals"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    company_domain: Mapped[str | None] = mapped_column(String(255), index=True)
    type: Mapped[str] = mapped_column(String(32), index=True)
    detected_at: Mapped[float] = mapped_column(Float, index=True)
    payload: Mapped[str] = mapped_column(Text)


class CacheRow(Base):
    __tablename__ = "cache_entries"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    namespace: Mapped[str] = mapped_column(String(32), index=True)
    content_hash: Mapped[str] = mapped_column(String(64), index=True)
    created_at: Mapped[float] = mapped_column(Float)
    expires_at: Mapped[float] = mapped_column(Float, index=True)
    value: Mapped[str] = mapped_column(Text)


class Database:
    """Engine, session factory and the lock that serializes writes."""

    def __init__(self, url: str) -> None:
        parsed = make_url(url)
        is_sqlite = parsed.get_backend_name() == "sqlite"
        if is_sqlite and parsed.database and parsed.database != ":memory:":
            Path(parsed.database).parent.mkdir(parents=True, exist_ok=True)
        self.engine = create_async_engine(parsed)
        if is_sqlite:

            @event.listens_for(self.engine.sync_engine, "connect")
            def _pragmas(connection: Any, _record: Any) -> None:
                cursor = connection.cursor()
                cursor.execute("PRAGMA busy_timeout=5000")
                cursor.execute("PRAGMA journal_mode=WAL")
                cursor.close()

        self._sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self._write_lock = asyncio.Lock()

    async def create_schema(self) -> None:
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

    @asynccontextmanager
    async def read(self) -> AsyncIterator[AsyncSession]:
        async with self._sessions() as session:
            yield session

    @asynccontextmanager
    async def write(self) -> AsyncIterator[AsyncSession]:
        """A transaction that commits on success and rolls back on error."""
        async with self._write_lock, self._sessions() as session, session.begin():
            yield session

    async def close(self) -> None:
        await self.engine.dispose()

    async def __aenter__(self) -> "Database":
        await self.create_schema()
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.close()


class RecordKind(StrEnum):
    JOBS = "jobs"
    DOCUMENTS = "documents"
    COMPANIES = "companies"
    CONTACTS = "contacts"
    SIGNALS = "signals"


_ROWS: dict[RecordKind, type[Base]] = {
    RecordKind.JOBS: JobRow,
    RecordKind.DOCUMENTS: DocumentRow,
    RecordKind.COMPANIES: CompanyRow,
    RecordKind.CONTACTS: ContactRow,
    RecordKind.SIGNALS: SignalRow,
}


_MODELS: dict[RecordKind, type[BaseModel]] = {
    RecordKind.JOBS: ScrapeJob,
    RecordKind.DOCUMENTS: RawDocument,
    RecordKind.COMPANIES: Company,
    RecordKind.CONTACTS: Contact,
    RecordKind.SIGNALS: Signal,
}


def _cell(value: Any) -> str:
    """One CSV cell. Text that a spreadsheet would run as a formula is quoted."""
    if value is None:
        return ""
    if isinstance(value, dict | list):
        return json.dumps(value, ensure_ascii=False)
    text = str(value)
    if isinstance(value, str) and text.lstrip().startswith(("=", "+", "-", "@")):
        return f"'{text}"
    return text


class Storage:
    """Repository for normalized records. Compliance rules apply to every write."""

    def __init__(self, database: Database, guard: ComplianceGuard) -> None:
        self._db = database
        self._guard = guard

    # -- jobs -----------------------------------------------------------

    async def save_job(self, job: ScrapeJob) -> None:
        async with self._db.write() as session:
            await session.merge(self._job_row(job))

    @staticmethod
    def _job_row(job: ScrapeJob) -> JobRow:
        return JobRow(
            id=job.id,
            status=job.status.value,
            created_at=job.created_at.timestamp(),
            updated_at=job.updated_at.timestamp(),
            payload=job.model_dump_json(),
        )

    async def get_job(self, job_id: str) -> ScrapeJob | None:
        async with self._db.read() as session:
            row = await session.get(JobRow, job_id)
            return None if row is None else ScrapeJob.model_validate_json(row.payload)

    async def list_jobs(self, status: JobStatus | None = None) -> list[ScrapeJob]:
        query = select(JobRow).order_by(JobRow.created_at, JobRow.id)
        if status is not None:
            query = query.where(JobRow.status == status.value)
        async with self._db.read() as session:
            rows = await session.scalars(query)
            return [ScrapeJob.model_validate_json(row.payload) for row in rows]

    async def recover_interrupted_jobs(self) -> int:
        """Return jobs left ``running`` by a crash to ``pending``. Call once at startup."""
        async with self._db.write() as session:
            rows = list(
                await session.scalars(
                    select(JobRow).where(JobRow.status == JobStatus.RUNNING.value)
                )
            )
            for row in rows:
                job = ScrapeJob.model_validate_json(row.payload)
                job.status = JobStatus.PENDING
                job.updated_at = utcnow()
                await session.merge(self._job_row(job))
        return len(rows)

    # -- documents ------------------------------------------------------

    async def save_document(self, document: RawDocument) -> None:
        """Identical content from one collector replaces the earlier copy."""
        key = content_hash(f"{document.url}\n{document.html_hash}\n{document.collector_used}")
        async with self._db.write() as session:
            await session.merge(
                DocumentRow(
                    key=key,
                    url=document.url,
                    url_hash=content_hash(document.url),
                    fetched_at=document.fetched_at.timestamp(),
                    payload=document.model_dump_json(),
                )
            )

    async def get_documents(self, url: str) -> list[RawDocument]:
        """Stored versions of a URL, newest first."""
        query = (
            select(DocumentRow)
            .where(DocumentRow.url_hash == content_hash(url))
            .order_by(DocumentRow.fetched_at.desc())
        )
        async with self._db.read() as session:
            rows = await session.scalars(query)
            return [RawDocument.model_validate_json(row.payload) for row in rows]

    # -- companies, contacts, signals -----------------------------------

    async def save_company(self, company: Company) -> Company:
        """Insert or merge by domain and return what was stored."""
        incoming = self._guard.sanitize_company(company)
        async with self._db.write() as session:
            row = await session.get(CompanyRow, incoming.domain, with_for_update=True)
            if row is not None:
                existing = Company.model_validate_json(row.payload)
                # Re-apply current rules to data stored under older ones.
                incoming = self._guard.sanitize_company(existing.merged_with(incoming))
            await session.merge(
                CompanyRow(
                    domain=incoming.domain,
                    updated_at=utcnow().timestamp(),
                    payload=incoming.model_dump_json(),
                )
            )
        return incoming

    async def get_company(self, domain: str) -> Company | None:
        async with self._db.read() as session:
            row = await session.get(CompanyRow, normalize_domain(domain))
            return None if row is None else Company.model_validate_json(row.payload)

    async def get_companies(self) -> dict[str, Company]:
        """Every stored company in one query, by domain (pages that list all dealers)."""
        async with self._db.read() as session:
            rows = await session.scalars(select(CompanyRow))
            return {row.domain: Company.model_validate_json(row.payload) for row in rows}

    async def save_contact(self, contact: Contact) -> bool:
        """Store a contact unless suppressed. Returns whether it was stored.

        A repeat sighting does not erase a known title or profile URL.
        """
        if not self._guard.may_keep_contact(contact):
            return False
        contact = self._guard.sanitize_contact(contact)
        async with self._db.write() as session:
            row = await session.get(ContactRow, contact.key, with_for_update=True)
            if row is not None:
                old = Contact.model_validate_json(row.payload)
                contact = contact.model_copy(
                    update={
                        "title": contact.title or old.title,
                        "profile_url": contact.profile_url or old.profile_url,
                    }
                )
            await session.merge(
                ContactRow(
                    key=contact.key,
                    company_domain=contact.company_domain,
                    updated_at=utcnow().timestamp(),
                    payload=contact.model_dump_json(),
                )
            )
        return True

    async def list_contacts(self, company_domain: str) -> list[Contact]:
        query = select(ContactRow).where(
            ContactRow.company_domain == normalize_domain(company_domain)
        )
        async with self._db.read() as session:
            rows = await session.scalars(query.order_by(ContactRow.key))
            contacts = [Contact.model_validate_json(row.payload) for row in rows]
        return [c for c in contacts if self._guard.may_keep_contact(c)]

    async def save_signal(self, signal: Signal) -> bool:
        """Store a signal once. Returns True if it is new.

        A repeat keeps the first detection date and the highest scores.
        """
        # The key uses the original text so that redaction cannot merge distinct signals.
        key = signal.key
        clean = self._guard.sanitize_signal(signal)
        async with self._db.write() as session:
            row = await session.get(SignalRow, key, with_for_update=True)
            if row is not None:
                old = Signal.model_validate_json(row.payload)
                clean = clean.model_copy(
                    update={
                        "detected_at": min(old.detected_at, clean.detected_at),
                        "published_at": clean.published_at or old.published_at,
                        "strength": max(old.strength, clean.strength),
                        "confidence": max(old.confidence, clean.confidence),
                    }
                )
            await session.merge(
                SignalRow(
                    key=key,
                    company_domain=clean.company_domain,
                    type=clean.type.value,
                    detected_at=clean.detected_at.timestamp(),
                    payload=clean.model_dump_json(),
                )
            )
        return row is None

    async def list_signals(self, company_domain: str | None = None) -> list[Signal]:
        query = select(SignalRow).order_by(SignalRow.detected_at.desc(), SignalRow.key)
        if company_domain is not None:
            query = query.where(SignalRow.company_domain == normalize_domain(company_domain))
        async with self._db.read() as session:
            rows = await session.scalars(query)
            return [Signal.model_validate_json(row.payload) for row in rows]

    # -- retention and export -------------------------------------------

    async def purge_expired(
        self, retention: RetentionDays, *, now: datetime | None = None
    ) -> dict[str, int]:
        """Delete records past their retention period. Unfinished jobs are kept."""
        moment = now or utcnow()

        def cutoff(days: int) -> float:
            return (moment - timedelta(days=days)).timestamp()

        statements = {
            "documents": delete(DocumentRow).where(
                DocumentRow.fetched_at < cutoff(retention.raw_documents)
            ),
            "signals": delete(SignalRow).where(SignalRow.detected_at < cutoff(retention.signals)),
            "contacts": delete(ContactRow).where(
                ContactRow.updated_at < cutoff(retention.contacts)
            ),
            "companies": delete(CompanyRow).where(
                CompanyRow.updated_at < cutoff(retention.companies)
            ),
            "jobs": delete(JobRow).where(
                JobRow.updated_at < cutoff(retention.jobs),
                JobRow.status.not_in([JobStatus.PENDING.value, JobStatus.RUNNING.value]),
            ),
            "cache": delete(CacheRow).where(CacheRow.expires_at <= moment.timestamp()),
        }
        counts: dict[str, int] = {}
        async with self._db.write() as session:
            for name, statement in statements.items():
                result = await session.execute(statement.returning(*statement.table.primary_key))
                counts[name] = len(result.all())
        return counts

    async def _payloads(self, kind: RecordKind) -> AsyncIterator[str]:
        """Stored records in key order. Suppressed contacts are left out."""
        row_type = _ROWS[kind]
        query = select(row_type).order_by(*row_type.__table__.primary_key)
        async with self._db.read() as session:
            async for row in await session.stream_scalars(query):
                payload: str = row.payload  # type: ignore[attr-defined]
                if kind is RecordKind.CONTACTS and not self._guard.may_keep_contact(
                    Contact.model_validate_json(payload)
                ):
                    continue
                yield payload

    async def export_jsonl(self, kind: RecordKind, path: Path) -> int:
        """Write one record per line. The file appears only when complete."""
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_name(f"{path.name}.partial")
        count = 0
        try:
            with partial.open("w", encoding="utf-8", newline="\n") as handle:
                async for payload in self._payloads(kind):
                    handle.write(payload + "\n")
                    count += 1
            partial.replace(path)
        finally:
            partial.unlink(missing_ok=True)
        return count

    async def export_csv(self, kind: RecordKind, path: Path) -> int:
        """Write a spreadsheet-safe CSV; nested values are JSON text inside a cell."""
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_name(f"{path.name}.partial")
        columns = list(_MODELS[kind].model_fields)
        count = 0
        try:
            # The byte order mark lets Excel recognise UTF-8.
            with partial.open("w", encoding="utf-8-sig", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(columns)
                async for payload in self._payloads(kind):
                    record = json.loads(payload)
                    writer.writerow([_cell(record.get(column)) for column in columns])
                    count += 1
            partial.replace(path)
        finally:
            partial.unlink(missing_ok=True)
        return count
