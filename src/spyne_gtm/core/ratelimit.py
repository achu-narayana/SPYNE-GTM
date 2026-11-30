"""Per-host politeness: token bucket with jitter, backoff and a circuit breaker."""

import asyncio
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

from spyne_gtm.core.config import RateLimitsConfig, RatePolicy
from spyne_gtm.core.log import get_logger
from spyne_gtm.core.models import SourceType

log = get_logger(__name__)


def parse_retry_after(value: str | None, *, now: datetime | None = None) -> float | None:
    """Seconds to wait, from a ``Retry-After`` header (delay or HTTP date)."""
    if not value:
        return None
    value = value.strip()
    if value.isascii() and value.isdigit():
        return float(value)
    try:
        moment = parsedate_to_datetime(value)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return max(0.0, (moment - (now or datetime.now(UTC))).total_seconds())


def backoff_delay(
    policy: RatePolicy,
    attempt: int,
    uniform: Callable[[float, float], float] = random.uniform,
) -> float:
    """Exponential delay for the n-th consecutive failure, between half and full size."""
    ceiling = min(
        policy.backoff_base_seconds * 2.0 ** min(max(attempt, 1) - 1, 30),
        policy.backoff_max_seconds,
    )
    return uniform(ceiling / 2, ceiling)


@dataclass
class _Bucket:
    tokens: float
    updated: float


class DomainRateLimiter:
    def __init__(
        self,
        config: RateLimitsConfig,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        uniform: Callable[[float, float], float] = random.uniform,
    ) -> None:
        self._config = config
        self._clock = clock
        self._sleep = sleep
        self._uniform = uniform
        self._buckets: dict[str, _Bucket] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._paused: dict[str, float] = {}

    def pause(self, host: str, seconds: float) -> None:
        """Hold every later request to ``host`` for at least ``seconds``."""
        until = self._clock() + seconds
        self._paused[host] = max(until, self._paused.get(host, until))

    async def _wait_out_pause(self, host: str) -> None:
        # A pause can be extended while we sleep. The margin absorbs float rounding.
        while (remaining := self._paused.get(host, 0.0) - self._clock()) > 1e-6:
            await self._sleep(remaining)

    async def acquire(
        self, host: str, source: SourceType, *, crawl_delay: float | None = None
    ) -> None:
        """Wait until one request to ``host`` is allowed.

        A robots.txt ``Crawl-delay`` lowers the rate and removes bursting.
        """
        policy = self._config.policy_for(host, source)
        rate = policy.requests_per_minute / 60
        burst = float(policy.burst)
        if crawl_delay and crawl_delay > 0:
            rate = min(rate, 1 / crawl_delay)
            burst = 1.0
        # The lock is held while waiting so that callers for one host queue up.
        async with self._locks.setdefault(host, asyncio.Lock()):
            await self._wait_out_pause(host)
            now = self._clock()
            bucket = self._buckets.setdefault(host, _Bucket(burst, now))
            bucket.tokens = min(burst, bucket.tokens + (now - bucket.updated) * rate)
            bucket.updated = now
            if bucket.tokens < 1:
                await self._sleep((1 - bucket.tokens) / rate)
                bucket.updated = self._clock()
                bucket.tokens = 1
            bucket.tokens -= 1
            await self._sleep(self._uniform(*policy.jitter_seconds))
            await self._wait_out_pause(host)


@dataclass(frozen=True)
class Refusal:
    """Why no request may go to a host now."""

    reason: str
    blocked: bool  # the host refused us, as opposed to failing or limiting
    retry_after_seconds: float


@dataclass
class _Circuit:
    failures: int = 0
    blocks: int = 0
    open_until: float | None = None
    reason: str = ""
    blocked: bool = False
    probe_started: float | None = None
    cooldown: float = 0.0


class CircuitBreaker:
    """Per-host breaker. Failures below the threshold pause the host with backoff.

    An open circuit refuses requests until its cooldown ends, then admits one probe.
    The probe's result closes the circuit or opens it again.
    """

    def __init__(
        self,
        config: RateLimitsConfig,
        limiter: DomainRateLimiter,
        *,
        clock: Callable[[], float] = time.monotonic,
        uniform: Callable[[float, float], float] = random.uniform,
    ) -> None:
        self._config = config
        self._limiter = limiter
        self._clock = clock
        self._uniform = uniform
        self._circuits: dict[str, _Circuit] = {}

    def refusal(self, host: str) -> Refusal | None:
        """Why a request would be refused now. Does not use up the probe."""
        circuit = self._circuits.get(host)
        if circuit is None or circuit.open_until is None:
            return None
        now = self._clock()
        if now < circuit.open_until:
            return Refusal(circuit.reason, circuit.blocked, circuit.open_until - now)
        # A probe that never reports back expires after one cooldown.
        if circuit.probe_started is not None and now - circuit.probe_started < circuit.cooldown:
            return Refusal(
                f"{circuit.reason}; waiting for a probe request",
                circuit.blocked,
                circuit.cooldown - (now - circuit.probe_started),
            )
        return None

    def admit(self, host: str) -> Refusal | None:
        """Like :meth:`refusal`, but a caller that gets ``None`` must send the request."""
        if refused := self.refusal(host):
            return refused
        circuit = self._circuits.get(host)
        if circuit is not None and circuit.open_until is not None:
            circuit.probe_started = self._clock()
        return None

    def success(self, host: str) -> None:
        circuit = self._circuits.get(host)
        # A late reply from before the circuit opened does not close it.
        if circuit is None or (circuit.open_until is not None and circuit.probe_started is None):
            return
        del self._circuits[host]

    def failure(
        self,
        host: str,
        source: SourceType,
        reason: str,
        *,
        retry_after: float | None = None,
    ) -> None:
        """A rate limit, server error or missing response."""
        policy = self._config.policy_for(host, source)
        circuit = self._circuits.setdefault(host, _Circuit())
        if circuit.open_until is not None and circuit.probe_started is None:
            if retry_after is not None:
                circuit.open_until = max(circuit.open_until, self._clock() + retry_after)
            return
        circuit.failures += 1
        probing = circuit.probe_started is not None
        if probing or circuit.failures >= policy.breaker_failure_threshold:
            cooldown = max(policy.breaker_cooldown_seconds, retry_after or 0.0)
            self._open(host, circuit, reason, cooldown, blocked=False)
        elif retry_after is not None and retry_after > policy.backoff_max_seconds:
            # Too long to wait inside a run.
            self._open(host, circuit, reason, retry_after, blocked=False)
        else:
            delay = backoff_delay(policy, circuit.failures, self._uniform)
            self._limiter.pause(host, max(delay, retry_after or 0.0))

    def blocked(self, host: str, source: SourceType, reason: str) -> None:
        """The host refused us: 401, 403 or a challenge page."""
        policy = self._config.policy_for(host, source)
        circuit = self._circuits.setdefault(host, _Circuit())
        if circuit.open_until is not None and circuit.probe_started is None:
            return
        circuit.blocks += 1
        if circuit.probe_started is not None or circuit.blocks >= policy.breaker_block_threshold:
            self._open(host, circuit, reason, policy.breaker_cooldown_seconds, blocked=True)
        else:
            self._limiter.pause(host, backoff_delay(policy, circuit.blocks, self._uniform))

    def _open(
        self, host: str, circuit: _Circuit, reason: str, cooldown: float, *, blocked: bool
    ) -> None:
        circuit.open_until = self._clock() + cooldown
        circuit.cooldown = cooldown
        circuit.reason = f"circuit open: {reason}"
        circuit.blocked = blocked
        circuit.probe_started = None
        log.warning("circuit_open", host=host, reason=reason, cooldown_seconds=round(cooldown))
