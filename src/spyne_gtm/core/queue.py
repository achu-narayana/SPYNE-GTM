"""Resumable jobs on asyncio, with status kept in storage.

A job's id comes from what it does, so submitting the same work again finds the
earlier record. ``JobQueue`` is a protocol so that Redis or Celery can replace the
local queue later. Run one process per database: starting a run returns every job
left ``running`` to ``pending``.
"""

import asyncio
import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from spyne_gtm.core.log import get_logger, job_context
from spyne_gtm.core.models import JobStatus, ScrapeJob, SourceType, content_hash, utcnow
from spyne_gtm.core.storage import Storage

#: Statuses that a resumed run does not repeat. Failed jobs are tried again.
_FINISHED = {JobStatus.SUCCEEDED, JobStatus.BLOCKED, JobStatus.SKIPPED}
log = get_logger(__name__)


@dataclass(frozen=True)
class JobOutcome:
    status: JobStatus
    reason: str = ""
    output: Any = None


@dataclass(frozen=True)
class JobReport:
    job: ScrapeJob
    outcome: JobOutcome
    resumed: bool = False  # finished by an earlier run, so not executed now


Handler = Callable[[ScrapeJob], Awaitable[JobOutcome]]


class JobQueue(Protocol):
    async def run(
        self, jobs: Sequence[ScrapeJob], handler: Handler, *, resume: bool = True
    ) -> list[JobReport]: ...


def make_job(
    pipeline: str, source: SourceType, target: str, params: dict[str, Any] | None = None
) -> ScrapeJob:
    details = {"pipeline": pipeline, **(params or {})}
    identity = json.dumps([source.value, target, details], sort_keys=True, default=str)
    return ScrapeJob(
        id=content_hash(identity)[:32], source_type=source, target=target, params=details
    )


class LocalJobQueue:
    def __init__(self, storage: Storage, concurrency: int = 5) -> None:
        if concurrency < 1:
            raise ValueError("concurrency must be at least 1")
        self._storage = storage
        self._concurrency = concurrency

    async def run(
        self, jobs: Sequence[ScrapeJob], handler: Handler, *, resume: bool = True
    ) -> list[JobReport]:
        """Run jobs and report them in input order. Duplicates run once."""
        if recovered := await self._storage.recover_interrupted_jobs():
            log.info("jobs_recovered", count=recovered)
        unique = list({job.id: job for job in jobs}.values())
        slots = asyncio.Semaphore(self._concurrency)
        reports: dict[str, JobReport] = {}
        pending: list[ScrapeJob] = []
        for job in unique:
            stored = await self._storage.get_job(job.id)
            if resume and stored is not None and stored.status in _FINISHED:
                outcome = JobOutcome(stored.status, stored.last_error or "")
                reports[job.id] = JobReport(stored, outcome, resumed=True)
                continue
            if stored is not None:
                job = job.model_copy(
                    update={"attempts": stored.attempts, "created_at": stored.created_at}
                )
            await self._save(job, JobStatus.PENDING)
            pending.append(job)

        async def execute(job: ScrapeJob) -> None:
            async with slots:
                job.attempts += 1
                await self._save(job, JobStatus.RUNNING)
                with job_context(job.id, target=job.target):
                    try:
                        outcome = await handler(job)
                    except Exception as exc:  # one job must not stop the run
                        reason = f"{type(exc).__name__}: {exc}"[:500]
                        log.error("job_failed", error=reason)
                        outcome = JobOutcome(JobStatus.FAILED, reason)
                    await self._save(job, outcome.status, outcome.reason)
                    log.info("job_finished", status=outcome.status.value, reason=outcome.reason)
                reports[job.id] = JobReport(job, outcome)

        async with asyncio.TaskGroup() as group:
            for job in pending:
                group.create_task(execute(job))
        return [reports[job.id] for job in unique]

    async def _save(self, job: ScrapeJob, status: JobStatus, reason: str = "") -> None:
        job.status = status
        job.last_error = reason or None
        job.updated_at = utcnow()
        await self._storage.save_job(job)
