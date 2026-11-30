"""Run one pipeline over the rows of a CSV file, as resumable jobs."""

import csv
from collections.abc import Callable, Mapping
from pathlib import Path

from pydantic import BaseModel

from spyne_gtm.core.models import ScrapeJob, SourceType
from spyne_gtm.core.queue import Handler, JobOutcome, JobReport, LocalJobQueue, make_job
from spyne_gtm.core.urls import normalize_domain
from spyne_gtm.pipelines.contact_discovery import discover_contacts
from spyne_gtm.pipelines.dealer_discovery import discover
from spyne_gtm.pipelines.dealer_site_audit import audit_site
from spyne_gtm.pipelines.runtime import Services
from spyne_gtm.pipelines.signal_monitor import monitor_signals

PIPELINES = ("dealer_site_audit", "contact_discovery", "dealer_discovery", "signal_monitor")
_SITE_COLUMNS = ("url", "website", "domain")


class InputError(ValueError):
    """The input file cannot be used."""


def read_rows(path: Path) -> list[dict[str, str]]:
    """Rows with lower-case column names. Blank rows are dropped."""
    try:
        with path.open(encoding="utf-8-sig", newline="") as handle:
            rows = [
                {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
                for row in csv.DictReader(handle)
            ]
    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        raise InputError(f"cannot read {path}: {exc}") from exc
    return [row for row in rows if any(row.values())]


def _site(row: Mapping[str, str]) -> str:
    value = next((row[c] for c in _SITE_COLUMNS if row.get(c)), "")
    if not value:
        raise InputError(f"needs a value in one of these columns: {', '.join(_SITE_COLUMNS)}")
    normalize_domain(value)  # raises for text that is not a public web address
    return value if "://" in value else f"https://{value}"


def build_jobs(pipeline: str, rows: list[dict[str, str]]) -> list[ScrapeJob]:
    """One job per row. Every problem row is reported before anything runs."""
    if pipeline not in PIPELINES:
        raise InputError(f"unknown pipeline '{pipeline}'; choose from {', '.join(PIPELINES)}")
    if not rows:
        raise InputError("the input file has no rows")
    jobs: list[ScrapeJob] = []
    problems: list[str] = []
    for number, row in enumerate(rows, start=2):  # line 1 is the header
        try:
            if pipeline in ("dealer_site_audit", "contact_discovery"):
                jobs.append(make_job(pipeline, SourceType.WEB, _site(row)))
                continue
            query = row.get("query", "")
            if not query:
                raise InputError("needs a value in the query column")
            if pipeline == "dealer_discovery":
                jobs.append(make_job(pipeline, SourceType.SEARCH, query))
                continue
            source = SourceType(row.get("source") or "search")
            if source is SourceType.WEB:
                raise InputError("source must be search or a platform")
            params = {k: row[k] for k in ("since", "location") if row.get(k)}
            jobs.append(make_job(pipeline, source, query, params))
        except ValueError as exc:
            problems.append(f"line {number}: {exc}")
    if problems:
        raise InputError("; ".join(problems[:10]))
    return jobs


def handler_for(services: Services) -> Handler:
    async def handle(job: ScrapeJob) -> JobOutcome:
        pipeline = job.params["pipeline"]
        result: BaseModel
        if pipeline == "dealer_site_audit":
            result = audit = await audit_site(services, job.target)
            return JobOutcome(audit.status, audit.reason, result)
        if pipeline == "contact_discovery":
            result = found = await discover_contacts(services, job.target)
            return JobOutcome(found.status, found.reason, result)
        if pipeline == "dealer_discovery":
            result = candidates = await discover(services, job.target)
            return JobOutcome(candidates.status, candidates.reason, result)
        result = signals = await monitor_signals(
            services,
            job.source_type,
            job.target,
            since=job.params.get("since"),
            location=job.params.get("location"),
        )
        return JobOutcome(signals.status, signals.reason, result)

    return handle


async def run_batch(
    services: Services,
    pipeline: str,
    path: Path,
    *,
    concurrency: int = 5,
    resume: bool = True,
    on_report: Callable[[JobReport], None] | None = None,
) -> list[JobReport]:
    jobs = build_jobs(pipeline, read_rows(path))
    handle = handler_for(services)

    async def reporting(job: ScrapeJob) -> JobOutcome:
        outcome = await handle(job)
        if on_report:
            on_report(JobReport(job, outcome))
        return outcome

    queue = LocalJobQueue(services.storage, concurrency)
    return await queue.run(jobs, reporting, resume=resume)
