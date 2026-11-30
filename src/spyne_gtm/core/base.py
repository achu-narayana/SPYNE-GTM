"""The interface every collector implements."""

from abc import ABC, abstractmethod
from typing import ClassVar, Self

from pydantic import Field

from spyne_gtm.core.models import (
    CollectOutcome,
    FallbackStep,
    RawDocument,
    Record,
    ScrapeJob,
)


class CollectionResult(Record):
    """What a collector achieved. Expected failures are outcomes, not exceptions."""

    outcome: CollectOutcome
    documents: list[RawDocument] = Field(default_factory=list)
    reason: str = ""
    retry_after_seconds: float | None = Field(default=None, ge=0)
    fallback_trail: list[FallbackStep] = Field(default_factory=list)


class BaseCollector(ABC):
    name: ClassVar[str]

    @abstractmethod
    def supports(self, job: ScrapeJob) -> bool:
        """Whether this collector can handle the job."""

    @abstractmethod
    async def collect(self, job: ScrapeJob) -> CollectionResult:
        """Run the job.

        Page collectors apply compliance, robots and rate limits themselves. For
        platform collectors the router applies compliance and rate limits.
        """

    async def is_healthy(self) -> bool:
        return True

    async def close(self) -> None:  # noqa: B027 - optional hook
        """Release browsers, processes and connections."""

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.close()
