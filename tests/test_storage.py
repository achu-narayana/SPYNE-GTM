import asyncio
import json
from datetime import timedelta
from pathlib import Path

import pytest

from factories import company, contact, document, provenance, signal
from spyne_gtm.core.compliance import ComplianceGuard, StaticDoNotContact
from spyne_gtm.core.config import AppConfig, RetentionDays
from spyne_gtm.core.models import JobStatus, ScrapeJob, SourceType, utcnow
from spyne_gtm.core.storage import Database, RecordKind, Storage


def _job(**overrides: object) -> ScrapeJob:
    return ScrapeJob.model_validate(
        {"source_type": SourceType.WEB, "target": "https://example.com", **overrides}
    )


async def test_job_save_update_and_list(storage: Storage) -> None:
    job = _job(params={"depth": 2})
    await storage.save_job(job)
    job.status = JobStatus.SUCCEEDED
    await storage.save_job(job)
    assert await storage.get_job(job.id) == job
    assert await storage.list_jobs(JobStatus.PENDING) == []
    assert await storage.list_jobs() == [job]
    assert await storage.get_job("missing") is None


async def test_interrupted_jobs_resume_after_restart(
    config: AppConfig, guard: ComplianceGuard
) -> None:
    running, done = _job(status=JobStatus.RUNNING), _job(status=JobStatus.SUCCEEDED)
    async with Database(config.settings.database_url) as first:
        store = Storage(first, guard)
        await store.save_job(running)
        await store.save_job(done)
    async with Database(config.settings.database_url) as second:
        store = Storage(second, guard)
        assert await store.recover_interrupted_jobs() == 1
        assert [j.id for j in await store.list_jobs(JobStatus.PENDING)] == [running.id]


async def test_documents_deduplicate_by_content(storage: Storage) -> None:
    older = document(fetched_at=utcnow() - timedelta(hours=1))
    await storage.save_document(older)
    await storage.save_document(document())
    await storage.save_document(document(body="<h1>Changed</h1>"))
    stored = await storage.get_documents("https://example-motors.com/")
    assert len(stored) == 2
    assert stored[0].fetched_at >= stored[1].fetched_at


async def test_company_upsert_merges_and_sanitizes(storage: Storage) -> None:
    await storage.save_company(company(inventory_count=50, emails=["jane@example-motors.com"]))
    saved = await storage.save_company(
        company(
            domain="www.Example-Motors.com",
            emails=["sales@example-motors.com"],
            sources=[provenance("https://example-motors.com/about")],
        )
    )
    assert saved.inventory_count == 50
    assert saved.emails == ["sales@example-motors.com"]
    assert await storage.get_company("https://example-motors.com/x") == saved


async def test_concurrent_company_writes_lose_nothing(storage: Storage) -> None:
    await asyncio.gather(
        *(
            storage.save_company(company(sources=[provenance(f"https://example-motors.com/{i}")]))
            for i in range(25)
        )
    )
    saved = await storage.get_company("example-motors.com")
    assert saved is not None
    assert len(saved.sources) == 25


async def test_signal_deduplication(storage: Storage) -> None:
    first = signal(strength=0.8, detected_at=utcnow() - timedelta(days=2))
    assert await storage.save_signal(first) is True
    assert await storage.save_signal(signal(strength=0.2)) is False
    (stored,) = await storage.list_signals()
    assert stored.strength == 0.8
    assert stored.detected_at == first.detected_at


async def test_redaction_does_not_merge_distinct_signals(storage: Storage) -> None:
    await storage.save_signal(signal(text="mail a@x.com"))
    await storage.save_signal(signal(text="mail b@x.com"))
    stored = await storage.list_signals()
    assert [s.text for s in stored] == ["mail [email removed]"] * 2


async def test_suppressed_contacts_are_not_stored_or_exported(
    database: Database, config: AppConfig, guard: ComplianceGuard, tmp_path: Path
) -> None:
    open_store = Storage(database, guard)
    assert await open_store.save_contact(contact(name="Later Suppressed")) is True
    strict = ComplianceGuard(
        config.settings.compliance,
        config.sources,
        do_not_contact=StaticDoNotContact(["name:Jane Doe", "name:Later Suppressed"]),
    )
    store = Storage(database, strict)
    assert await store.save_contact(contact()) is False
    assert await store.list_contacts("example-motors.com") == []
    target = tmp_path / "contacts.jsonl"
    assert await store.export_jsonl(RecordKind.CONTACTS, target) == 0
    assert target.read_text(encoding="utf-8") == ""


async def test_export_jsonl(storage: Storage, tmp_path: Path) -> None:
    await storage.save_company(company(name="Müller Autos"))
    await storage.save_company(company(domain="second.com"))
    target = tmp_path / "out" / "companies.jsonl"
    assert await storage.export_jsonl(RecordKind.COMPANIES, target) == 2
    rows = [json.loads(line) for line in target.read_text(encoding="utf-8").splitlines()]
    assert [r["domain"] for r in rows] == ["example-motors.com", "second.com"]
    assert rows[0]["name"] == "Müller Autos"
    assert list(target.parent.iterdir()) == [target]


@pytest.mark.parametrize("kind", list(RecordKind))
async def test_every_kind_exports_when_empty(
    storage: Storage, tmp_path: Path, kind: RecordKind
) -> None:
    assert await storage.export_jsonl(kind, tmp_path / f"{kind}.jsonl") == 0


async def test_retention_purge(storage: Storage) -> None:
    long_ago = utcnow() - timedelta(days=400)
    await storage.save_document(document(fetched_at=long_ago))
    await storage.save_signal(signal(detected_at=long_ago))
    await storage.save_signal(signal(text="recent"))
    await storage.save_job(_job(status=JobStatus.SUCCEEDED, updated_at=long_ago))
    await storage.save_job(_job(status=JobStatus.PENDING, updated_at=long_ago))
    await storage.save_company(company())
    await storage.save_contact(contact())

    counts = await storage.purge_expired(RetentionDays())
    assert counts == {
        "documents": 1,
        "signals": 1,
        "contacts": 0,
        "companies": 0,
        "jobs": 1,
        "cache": 0,
    }
    assert [s.text for s in await storage.list_signals()] == ["recent"]
    assert len(await storage.list_jobs()) == 1

    later = await storage.purge_expired(RetentionDays(), now=utcnow() + timedelta(days=400))
    assert later["companies"] == 1
    assert later["contacts"] == 1


async def test_failed_write_rolls_back(database: Database, storage: Storage) -> None:
    job = _job()

    async def write_then_fail() -> None:
        async with database.write() as session:
            session.add(Storage._job_row(job))
            await session.flush()
            raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        await write_then_fail()
    assert await storage.get_job(job.id) is None


async def test_repeat_contact_keeps_known_fields(storage: Storage) -> None:
    await storage.save_contact(contact(profile_url="https://example-motors.com/team#jane"))
    await storage.save_contact(contact(title=None))
    (stored,) = await storage.list_contacts("example-motors.com")
    assert stored.title == "Inventory Manager"
    assert stored.profile_url == "https://example-motors.com/team#jane"
