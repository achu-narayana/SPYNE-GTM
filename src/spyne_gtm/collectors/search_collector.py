"""Web search for discovery, through whichever collector serves ``search`` jobs."""

from typing import Protocol

from spyne_gtm.core.base import BaseCollector, CollectionResult
from spyne_gtm.core.models import ScrapeJob, SourceType


class JobCollector(Protocol):
    async def collect(self, job: ScrapeJob) -> CollectionResult: ...


class SearchCollector(BaseCollector):
    """Builds search jobs and passes them to the router (compliance, pacing, trail)."""

    name = "search"

    def __init__(self, router: JobCollector) -> None:
        self._router = router

    def supports(self, job: ScrapeJob) -> bool:
        return job.source_type is SourceType.SEARCH

    async def collect(self, job: ScrapeJob) -> CollectionResult:
        return await self._router.collect(job)

    async def search(self, query: str, *, limit: int = 10) -> CollectionResult:
        return await self.collect(
            ScrapeJob(source_type=SourceType.SEARCH, target=query, params={"limit": limit})
        )
