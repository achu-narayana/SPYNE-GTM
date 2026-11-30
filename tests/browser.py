"""Shared pieces for tests that drive a real browser against the local site."""

from urllib.parse import urlsplit

import httpx

from spyne_gtm.collectors.gate import FetchGate
from spyne_gtm.core.compliance import ComplianceGuard
from spyne_gtm.core.config import AppConfig
from spyne_gtm.core.netguard import NetworkPolicy
from spyne_gtm.core.robots import RobotsGate, RobotsResponse

BROWSER_ARGS = ["--host-resolver-rules=MAP *.test 127.0.0.1"]


async def _resolve(_host: str) -> list[str]:
    return ["93.184.216.34"]


async def _robots_from_local(url: str, agent: str) -> RobotsResponse:
    parts = urlsplit(url)
    async with httpx.AsyncClient() as client:
        response = await client.get(
            f"http://127.0.0.1:{parts.port}{parts.path}", headers={"User-Agent": agent}
        )
    return RobotsResponse(response.status_code, response.text)


def local_gate(config: AppConfig) -> FetchGate:
    """The real gate, with ``*.test`` treated as public and robots.txt read locally."""
    network = NetworkPolicy(_resolve)
    return FetchGate(
        ComplianceGuard(config.settings.compliance, config.sources),
        config.sources,
        network,
        RobotsGate(config.settings.user_agent, network, fetcher=_robots_from_local),
    )


def make_fast(config: AppConfig) -> AppConfig:
    """The shipped config with delays shrunk."""
    policy = config.rate_limits.default
    policy.requests_per_minute = 6000
    policy.burst = 50
    policy.jitter_seconds = (0.0, 0.0)
    policy.backoff_base_seconds = 0.02
    policy.backoff_max_seconds = 2.0
    config.settings.crawl.settle_seconds = 0.1
    config.settings.crawl.page_timeout_ms = 20000
    config.settings.playwright.network_idle_ms = 2000
    config.settings.playwright.scroll_delay_seconds = 1.0
    return config
