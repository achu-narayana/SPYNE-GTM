"""Search one source and keep the results that carry a buying signal."""

from typing import Any

from pydantic import Field

from spyne_gtm.core.models import (
    CollectOutcome,
    JobStatus,
    RawDocument,
    Record,
    ScrapeJob,
    Signal,
    SourceType,
)
from spyne_gtm.extractors.signals import signal_terms, signals_from_document
from spyne_gtm.pipelines.runtime import Services, job_status


class SignalResult(Record):
    source: SourceType
    query: str
    status: JobStatus
    reason: str = ""
    retry_after_seconds: float | None = None
    documents: list[RawDocument] = Field(default_factory=list)
    signals: list[Signal] = Field(default_factory=list)
    new_signals: int = 0


async def monitor_signals(
    services: Services,
    source: SourceType,
    query: str,
    *,
    since: str | None = None,
    limit: int = 10,
    location: str | None = None,
    save: bool = True,
) -> SignalResult:
    """``source`` is a platform or ``search``. For LinkedIn the query is job keywords."""
    if source is SourceType.WEB:
        raise ValueError("signals come from search or a platform; use audit-site for websites")
    params: dict[str, Any] = {"limit": limit}
    if since:
        params["since"] = since
    if location:
        params["location"] = location
    collected = await services.router.collect(
        ScrapeJob(source_type=source, target=query, params=params)
    )
    status = job_status(collected.outcome)
    if collected.outcome is CollectOutcome.INCOMPLETE:
        status = JobStatus.FAILED  # nothing usable came back
    job_listing = source is SourceType.LINKEDIN
    terms = signal_terms(services.config.icp, extra_hiring=[query] if job_listing else [])
    signals = [
        signal
        for document in collected.documents
        for signal in signals_from_document(document, terms, job_listing=job_listing)
    ]
    new = 0
    if save:
        for document in collected.documents:
            await services.storage.save_document(document)
        for signal in signals:
            new += await services.storage.save_signal(signal)
    return SignalResult(
        source=source,
        query=query,
        status=status,
        reason=collected.reason,
        retry_after_seconds=collected.retry_after_seconds,
        documents=collected.documents,
        signals=[services.guard.sanitize_signal(s) for s in signals],
        new_signals=new,
    )
