"""The checks every direct web fetch passes: compliance, network address, robots.txt."""

from dataclasses import dataclass
from urllib.parse import urlsplit

from spyne_gtm.core.compliance import ComplianceGuard, platform_for_host
from spyne_gtm.core.config import SourcesConfig
from spyne_gtm.core.models import CollectOutcome, SourceType
from spyne_gtm.core.netguard import NetworkPolicy
from spyne_gtm.core.robots import RobotsGate


@dataclass(frozen=True)
class GateDecision:
    allowed: bool
    reason: str = ""
    outcome: CollectOutcome = CollectOutcome.OK
    crawl_delay: float | None = None


class FetchGate:
    def __init__(
        self,
        guard: ComplianceGuard,
        sources: SourcesConfig,
        network: NetworkPolicy,
        robots: RobotsGate,
    ) -> None:
        self._guard = guard
        self._sources = sources
        self.network = network
        self._robots = robots

    async def check(self, url: str, source: SourceType = SourceType.WEB) -> GateDecision:
        compliance = self._guard.check(source, url)
        if not compliance.allowed:
            return GateDecision(False, compliance.reason, CollectOutcome.SKIPPED)
        host = urlsplit(url).hostname or ""
        if not await self.network.is_public(host):
            return GateDecision(
                False, f"{host} does not resolve to a public address", CollectOutcome.SKIPPED
            )
        # The strictest setting among the job's source and the URL's platform applies.
        involved = {source, platform_for_host(host) or source}
        if not any(self._sources.sources[s].respect_robots for s in involved):
            return GateDecision(True)
        robots = await self._robots.check(url)
        if robots.allowed:
            return GateDecision(True, crawl_delay=robots.crawl_delay)
        outcome = CollectOutcome.UNAVAILABLE if robots.deferred else CollectOutcome.SKIPPED
        return GateDecision(False, robots.reason, outcome)
