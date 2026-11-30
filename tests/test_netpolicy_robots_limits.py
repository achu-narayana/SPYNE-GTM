import asyncio
import time
from collections.abc import Callable
from datetime import UTC, datetime

import httpx
import pytest

from spyne_gtm.core.config import AppConfig
from spyne_gtm.core.models import SourceType
from spyne_gtm.core.netguard import NetworkPolicy
from spyne_gtm.core.ratelimit import (
    CircuitBreaker,
    DomainRateLimiter,
    backoff_delay,
    parse_retry_after,
)
from spyne_gtm.core.robots import RobotsGate, RobotsResponse

PUBLIC = "93.184.216.34"


def resolver(*addresses: str):  # type: ignore[no-untyped-def]
    async def resolve(_host: str) -> list[str]:
        return list(addresses)

    return resolve


@pytest.mark.parametrize(
    ("addresses", "public"),
    [
        ([PUBLIC], True),
        (["2606:4700::6810:84e5"], True),
        (["127.0.0.1"], False),
        (["10.0.0.5"], False),
        (["169.254.169.254"], False),
        (["::1"], False),
        (["fe80::1%eth0"], False),
        ([PUBLIC, "192.168.1.1"], False),
        ([], False),
    ],
)
async def test_only_global_addresses_pass(addresses: list[str], public: bool) -> None:
    assert await NetworkPolicy(resolver(*addresses)).is_public("example.com") is public


async def test_resolution_failure_is_not_public_and_not_cached() -> None:
    calls = 0

    async def flaky(_host: str) -> list[str]:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError("temporary")
        return [PUBLIC]

    policy = NetworkPolicy(flaky)
    assert not await policy.is_public("example.com")
    assert await policy.is_public("example.com")
    assert await policy.is_public("example.com")
    assert calls == 2


async def test_literal_addresses_never_resolve() -> None:
    assert not await NetworkPolicy(resolver(PUBLIC)).is_public("127.0.0.1")


class Fetcher:
    def __init__(self, *responses: RobotsResponse | Exception) -> None:
        self.responses = list(responses)
        self.urls: list[str] = []

    async def __call__(self, url: str, _agent: str) -> RobotsResponse:
        self.urls.append(url)
        response = self.responses[min(len(self.urls), len(self.responses)) - 1]
        if isinstance(response, Exception):
            raise response
        return response


def gate(
    fetcher: Fetcher,
    *,
    error_ttl_seconds: float = 300,
    clock: Callable[[], float] = time.monotonic,
) -> RobotsGate:
    return RobotsGate(
        "SpyneGTMBot/0.1 (+x)",
        NetworkPolicy(resolver(PUBLIC)),
        fetcher=fetcher,
        error_ttl_seconds=error_ttl_seconds,
        clock=clock,
    )


async def test_rules_agent_matching_and_crawl_delay() -> None:
    text = "User-agent: SpyneGTMBot\nDisallow: /no\nCrawl-delay: 7\n\nUser-agent: *\nDisallow: /\n"
    fetcher = Fetcher(RobotsResponse(200, text))
    robots = gate(fetcher)
    allowed = await robots.check("https://example.com/yes")
    assert allowed.allowed
    assert allowed.crawl_delay == 7
    assert not (await robots.check("https://example.com/no/page")).allowed
    assert fetcher.urls == ["https://example.com/robots.txt"]


@pytest.mark.parametrize("status", [401, 403, 404, 410])
async def test_client_errors_allow(status: int) -> None:
    assert (await gate(Fetcher(RobotsResponse(status))).check("https://example.com/a")).allowed


@pytest.mark.parametrize(
    "failure",
    [RobotsResponse(500), RobotsResponse(503), RobotsResponse(429), httpx.ConnectError("x")],
)
async def test_unknown_rules_defer(failure: RobotsResponse | Exception) -> None:
    decision = await gate(Fetcher(failure)).check("https://example.com/a")
    assert not decision.allowed
    assert decision.deferred


async def test_errors_are_retried_after_a_short_ttl() -> None:
    now = [0.0]
    fetcher = Fetcher(RobotsResponse(500), RobotsResponse(404))
    robots = gate(fetcher, error_ttl_seconds=60, clock=lambda: now[0])
    assert not (await robots.check("https://example.com/")).allowed
    assert not (await robots.check("https://example.com/")).allowed
    now[0] = 61
    assert (await robots.check("https://example.com/")).allowed
    assert len(fetcher.urls) == 2


async def test_redirects_are_followed_and_checked() -> None:
    fetcher = Fetcher(
        RobotsResponse(301, location="https://www.example.com/robots.txt"),
        RobotsResponse(200, "User-agent: *\nDisallow: /"),
    )
    assert not (await gate(fetcher).check("https://example.com/a")).allowed
    private = Fetcher(RobotsResponse(302, location="http://127.0.0.1/robots.txt"))
    decision = await gate(private).check("https://example.com/a")
    assert not decision.allowed
    assert len(private.urls) == 1


class FakeTime:
    def __init__(self) -> None:
        self.now = 0.0

    def clock(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds


def limiter(config: AppConfig, fake: FakeTime, jitter: float = 0.0) -> DomainRateLimiter:
    return DomainRateLimiter(
        config.rate_limits, clock=fake.clock, sleep=fake.sleep, uniform=lambda *_: jitter
    )


async def test_burst_then_steady_rate(config: AppConfig) -> None:
    fake = FakeTime()
    limit = limiter(config, fake)
    stamps = []
    for _ in range(4):
        await limit.acquire("a.com", SourceType.WEB)
        stamps.append(fake.now)
    assert stamps == pytest.approx([0, 0, 3, 6])  # 20 per minute, burst of 2


async def test_hosts_are_independent_and_jittered(config: AppConfig) -> None:
    fake = FakeTime()
    limit = limiter(config, fake, jitter=0.5)
    await limit.acquire("a.com", SourceType.WEB)
    await limit.acquire("b.com", SourceType.WEB)
    assert fake.now == pytest.approx(1.0)


async def test_crawl_delay_removes_burst(config: AppConfig) -> None:
    fake = FakeTime()
    limit = limiter(config, fake)
    stamps = []
    for _ in range(3):
        await limit.acquire("a.com", SourceType.WEB, crawl_delay=10)
        stamps.append(fake.now)
    assert stamps == pytest.approx([0, 10, 20])


async def test_concurrent_callers_queue(config: AppConfig) -> None:
    fake = FakeTime()
    limit = limiter(config, fake)
    await asyncio.gather(*(limit.acquire("a.com", SourceType.LINKEDIN) for _ in range(4)))
    assert fake.now == pytest.approx(30)  # 4 per minute, burst of 2


async def test_pause_holds_one_host(config: AppConfig) -> None:
    fake = FakeTime()
    limit = limiter(config, fake)
    limit.pause("a.com", 20)
    limit.pause("a.com", 5)  # a shorter pause never shortens a longer one
    await limit.acquire("b.com", SourceType.WEB)
    assert fake.now == 0
    await limit.acquire("a.com", SourceType.WEB)
    assert fake.now == pytest.approx(20)


@pytest.mark.parametrize(
    ("header", "seconds"),
    [
        ("120", 120.0),
        (" 0 ", 0.0),
        ("Sun, 29 Nov 2026 12:01:00 GMT", 60.0),
        ("Sun, 29 Nov 2026 11:00:00 GMT", 0.0),
        ("soon", None),
        ("-5", None),
        ("", None),
        (None, None),
    ],
)
def test_retry_after_forms(header: str | None, seconds: float | None) -> None:
    now = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
    assert parse_retry_after(header, now=now) == seconds


def test_backoff_doubles_up_to_the_cap(config: AppConfig) -> None:
    policy = config.rate_limits.default  # base 2 s, cap 120 s
    delays = [backoff_delay(policy, n, lambda _low, high: high) for n in (1, 2, 3, 10, 10_000)]
    assert delays == [2, 4, 8, 120, 120]
    assert backoff_delay(policy, 3, lambda low, _high: low) == 4


def breaker(config: AppConfig, fake: FakeTime) -> tuple[CircuitBreaker, DomainRateLimiter]:
    limit = limiter(config, fake)
    circuit = CircuitBreaker(
        config.rate_limits, limit, clock=fake.clock, uniform=lambda _low, high: high
    )
    return circuit, limit


async def test_failures_back_off_then_open(config: AppConfig) -> None:
    fake = FakeTime()
    circuit, limit = breaker(config, fake)
    for expected in (2, 6, 14, 30):  # pauses of 2, 4, 8 and 16 seconds
        circuit.failure("a.com", SourceType.WEB, "HTTP 503")
        assert circuit.refusal("a.com") is None
        await limit.acquire("a.com", SourceType.WEB)
        assert fake.now == pytest.approx(expected)
    circuit.failure("a.com", SourceType.WEB, "HTTP 503")  # the fifth opens it
    refusal = circuit.refusal("a.com")
    assert refusal is not None
    assert not refusal.blocked
    assert refusal.retry_after_seconds == pytest.approx(900)
    assert circuit.refusal("b.com") is None


def test_half_open_admits_one_probe(config: AppConfig) -> None:
    fake = FakeTime()
    circuit, _ = breaker(config, fake)
    for _ in range(2):
        circuit.blocked("a.com", SourceType.WEB, "HTTP 403")
    refusal = circuit.admit("a.com")
    assert refusal is not None
    assert refusal.blocked
    circuit.success("a.com")  # a late reply must not close it
    assert circuit.refusal("a.com") is not None

    fake.now = 901
    assert circuit.refusal("a.com") is None  # looking does not use the probe
    assert circuit.admit("a.com") is None
    assert circuit.admit("a.com") is not None
    circuit.failure("a.com", SourceType.WEB, "HTTP 500")
    assert circuit.refusal("a.com") is not None  # one failed probe reopens it

    fake.now = 1900
    assert circuit.admit("a.com") is None
    circuit.success("a.com")
    assert circuit.admit("a.com") is None
    assert circuit.admit("a.com") is None


def test_unanswered_probe_expires(config: AppConfig) -> None:
    fake = FakeTime()
    circuit, _ = breaker(config, fake)
    for _ in range(2):
        circuit.blocked("a.com", SourceType.WEB, "HTTP 403")
    fake.now = 901
    assert circuit.admit("a.com") is None
    fake.now = 1500
    assert circuit.admit("a.com") is not None
    fake.now = 1802
    assert circuit.admit("a.com") is None


def test_success_resets_the_counts(config: AppConfig) -> None:
    circuit, _ = breaker(config, FakeTime())
    for _ in range(3):
        circuit.blocked("a.com", SourceType.WEB, "HTTP 403")
        circuit.success("a.com")
    assert circuit.refusal("a.com") is None


def test_long_retry_after_opens_at_once(config: AppConfig) -> None:
    circuit, _ = breaker(config, FakeTime())
    circuit.failure("a.com", SourceType.WEB, "HTTP 429", retry_after=3600)
    refusal = circuit.refusal("a.com")
    assert refusal is not None
    assert refusal.retry_after_seconds == pytest.approx(3600)
    circuit.failure("a.com", SourceType.WEB, "HTTP 429", retry_after=7200)
    later = circuit.refusal("a.com")
    assert later is not None
    assert later.retry_after_seconds == pytest.approx(7200)


async def test_short_retry_after_is_honoured(config: AppConfig) -> None:
    fake = FakeTime()
    circuit, limit = breaker(config, fake)
    circuit.failure("a.com", SourceType.WEB, "HTTP 429", retry_after=45)
    await limit.acquire("a.com", SourceType.WEB)
    assert fake.now == pytest.approx(45)
