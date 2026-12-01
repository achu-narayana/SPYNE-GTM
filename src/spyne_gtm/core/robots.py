"""robots.txt gate following RFC 9309.

A 4xx answer allows crawling. Server errors, 429 and network failures defer it,
because the site's rules are unknown.
"""

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

import httpx
from protego import Protego

from spyne_gtm.core.http import tls
from spyne_gtm.core.netguard import NetworkPolicy

MAX_BYTES = 500 * 1024
MAX_REDIRECTS = 5


@dataclass(frozen=True)
class RobotsResponse:
    status: int
    text: str = ""
    location: str | None = None


@dataclass(frozen=True)
class RobotsDecision:
    allowed: bool
    reason: str = ""
    crawl_delay: float | None = None
    deferred: bool = False  # rules unknown; worth retrying later


@dataclass(frozen=True)
class _Rules:
    parser: Protego | None  # None with no problem means "everything allowed"
    problem: str = ""


RobotsFetcher = Callable[[str, str], Awaitable[RobotsResponse]]


async def http_fetch(url: str, user_agent: str) -> RobotsResponse:
    """One request without automatic redirects, reading at most ``MAX_BYTES``."""
    async with (
        httpx.AsyncClient(timeout=10, follow_redirects=False, verify=tls()) as client,
        client.stream("GET", url, headers={"User-Agent": user_agent}) as response,
    ):
        body = bytearray()
        if response.is_success:
            async for chunk in response.aiter_bytes():
                body.extend(chunk)
                if len(body) >= MAX_BYTES:
                    break
        return RobotsResponse(
            response.status_code,
            bytes(body[:MAX_BYTES]).decode("utf-8", errors="replace"),
            response.headers.get("location"),
        )


class RobotsGate:
    def __init__(
        self,
        user_agent: str,
        network: NetworkPolicy,
        *,
        fetcher: RobotsFetcher = http_fetch,
        ttl_seconds: float = 86400,
        error_ttl_seconds: float = 300,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._user_agent = user_agent
        self._network = network
        self._fetch = fetcher
        self._ttl = ttl_seconds
        self._error_ttl = error_ttl_seconds
        self._clock = clock
        self._cache: dict[str, tuple[float, _Rules]] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def check(self, url: str) -> RobotsDecision:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}".lower()
        async with self._locks.setdefault(origin, asyncio.Lock()):
            cached = self._cache.get(origin)
            if cached is None or cached[0] <= self._clock():
                rules = await self._load(f"{origin}/robots.txt")
                ttl = self._error_ttl if rules.problem else self._ttl
                cached = (self._clock() + ttl, rules)
                self._cache[origin] = cached
        rules = cached[1]
        if rules.problem:
            return RobotsDecision(False, rules.problem, deferred=True)
        if rules.parser is None:
            return RobotsDecision(True)
        if not rules.parser.can_fetch(url, self._user_agent):
            return RobotsDecision(False, "disallowed by robots.txt")
        delay = rules.parser.crawl_delay(self._user_agent)
        return RobotsDecision(True, crawl_delay=None if delay is None else float(delay))

    async def _load(self, url: str) -> _Rules:
        for _ in range(MAX_REDIRECTS + 1):
            parts = urlsplit(url)
            if parts.scheme not in {"http", "https"} or not await self._network.is_public(
                parts.hostname or ""
            ):
                return _Rules(None, "robots.txt host is not a reachable public address")
            try:
                response = await self._fetch(url, self._user_agent)
            except (httpx.HTTPError, OSError, TimeoutError) as exc:
                return _Rules(None, f"robots.txt unreachable ({type(exc).__name__})")
            status = response.status
            if 300 <= status < 400 and response.location:
                url = urljoin(url, response.location)
                continue
            if 200 <= status < 300:
                return _Rules(Protego.parse(response.text))
            if 400 <= status < 500 and status != 429:
                return _Rules(None)
            return _Rules(None, f"robots.txt returned HTTP {status}")
        return _Rules(None)  # too many redirects counts as "unavailable": allow
