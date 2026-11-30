"""Opt-in checks against the installed Agent Reach and the live services.

Run with ``GTM_LIVE_TESTS=1 pytest -m live``. Only routes that use no browser and no
login are called, and Exa is left alone because its free allowance is small.
"""

import os

import pytest

from conftest import PROJECT_ROOT
from spyne_gtm.collectors.agent_reach_collector import AgentReachCollector
from spyne_gtm.core.cache import ContentCache
from spyne_gtm.core.compliance import ComplianceGuard
from spyne_gtm.core.config import load_config
from spyne_gtm.core.models import CollectOutcome, ScrapeJob, SourceType
from spyne_gtm.core.netguard import NetworkPolicy
from spyne_gtm.core.ratelimit import DomainRateLimiter
from spyne_gtm.core.robots import RobotsGate
from spyne_gtm.core.storage import Database

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(os.environ.get("GTM_LIVE_TESTS") != "1", reason="live tests are opt-in"),
]


@pytest.fixture
def collector(database: Database) -> AgentReachCollector:
    config = load_config(PROJECT_ROOT / "config")
    return AgentReachCollector(
        config,
        ComplianceGuard(config.settings.compliance, config.sources),
        DomainRateLimiter(config.rate_limits),
        RobotsGate(config.settings.user_agent, NetworkPolicy()),
        ContentCache(database),
    )


async def test_installed_version_offers_the_expected_actions(
    collector: AgentReachCollector,
) -> None:
    found = {(c.source, c.action): c for c in await collector.capabilities()}
    for key in (
        (SourceType.GITHUB, "search"),
        (SourceType.YOUTUBE, "search"),
        (SourceType.SEARCH, "search"),
        (SourceType.REDDIT, "search"),
    ):
        assert found[key].available, found[key].reason


@pytest.mark.parametrize("source", [SourceType.GITHUB, SourceType.YOUTUBE])
async def test_search_returns_documents(collector: AgentReachCollector, source: SourceType) -> None:
    job = ScrapeJob(source_type=source, target="car dealership inventory", params={"limit": 2})
    result = await collector.collect(job)
    if result.outcome is CollectOutcome.RATE_LIMITED:
        pytest.skip(result.reason)
    assert result.outcome is CollectOutcome.OK, result.reason
    assert result.documents
