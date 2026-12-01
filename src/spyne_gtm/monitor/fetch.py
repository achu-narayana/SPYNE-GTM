"""Polite HTTP for watching news pages and feeds.

Every request:
- passes the compliance guard (blocklist, allowlist, source rules)
- follows robots.txt
- waits a minimum gap per site
- has a size cap

Real websites are refused while the User-Agent still has the contact placeholder, and only
public addresses are fetched. Reserved ``.test`` hosts (the invented demo dealers) are sent
to a local demo web server when ``GTM_DEMO_WEB`` is set, and refused otherwise.
"""

import asyncio
import time
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

import httpx
from protego import Protego

from spyne_gtm.core.compliance import ComplianceGuard
from spyne_gtm.core.config import AppConfig
from spyne_gtm.core.http import tls
from spyne_gtm.core.models import SourceType
from spyne_gtm.core.netguard import NetworkPolicy
from spyne_gtm.sales.demo import is_reserved_domain

MAX_BYTES = 1_000_000
MAX_REDIRECTS = 3


@dataclass(frozen=True)
class Page:
    url: str
    status: int
    text: str
    content_type: str


@dataclass(frozen=True)
class Refused:
    url: str
    reason: str


class PoliteFetcher:
    def __init__(
        self,
        config: AppConfig,
        guard: ComplianceGuard,
        *,
        demo_web: str | None = None,
        network: NetworkPolicy | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: object = asyncio.sleep,
    ) -> None:
        self._config = config
        self._guard = guard
        self._demo_web = demo_web.rstrip("/") if demo_web else None
        self._network = network or NetworkPolicy()
        self._user_agent = config.settings.user_agent
        self._client = httpx.AsyncClient(
            verify=tls(),
            timeout=20.0,
            follow_redirects=False,
            transport=transport,
            headers={"User-Agent": self._user_agent},
        )
        self._robots: dict[str, Protego | None] = {}
        self._last: dict[str, float] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._sleep = sleep

    async def aclose(self) -> None:
        await self._client.aclose()

    def _gap(self, host: str) -> float:
        policy = self._config.rate_limits.policy_for(host, SourceType.WEB)
        return 60.0 / policy.requests_per_minute

    async def _permit(self, url: str) -> str | None:
        """Reason to refuse this URL, or None."""
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if parts.scheme not in {"http", "https"} or not host:
            return "not a web address"
        decision = self._guard.check(SourceType.WEB, url)
        if not decision.allowed:
            return decision.reason
        if is_reserved_domain(host):
            if self._demo_web is None:
                return "invented demo dealer; start the demo web server (GTM_DEMO_WEB)"
            return None
        if not self._config.has_contact_in_user_agent:
            return "set a contact in user_agent before visiting real websites"
        if not await self._network.is_public(host):
            return "address is not public"
        return None

    async def _raw(self, url: str) -> httpx.Response:
        parts = urlsplit(url)
        host = parts.hostname or ""
        target, headers = url, {}
        if is_reserved_domain(host) and self._demo_web:
            path = parts.path or "/"
            target = f"{self._demo_web}{path}" + (f"?{parts.query}" if parts.query else "")
            headers["Host"] = host
        async with self._locks.setdefault(host, asyncio.Lock()):
            wait = self._last.get(host, -1e9) + self._gap(host) - time.monotonic()
            if wait > 0:
                await self._sleep(wait)  # type: ignore[operator]
            self._last[host] = time.monotonic()
        async with self._client.stream("GET", target, headers=headers) as response:
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body.extend(chunk)
                if len(body) >= MAX_BYTES:
                    break
            response._content = bytes(body[:MAX_BYTES])
        return response

    async def _allowed_by_robots(self, url: str) -> bool:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}".lower()
        if origin not in self._robots:
            try:
                response = await self._raw(f"{origin}/robots.txt")
                self._robots[origin] = (
                    Protego.parse(response.text) if response.status_code == 200 else None
                )
            except httpx.HTTPError:
                self._robots[origin] = None
        rules = self._robots[origin]
        return rules is None or rules.can_fetch(url, self._user_agent)

    async def get(self, url: str) -> Page | Refused:
        for _ in range(MAX_REDIRECTS + 1):
            if (reason := await self._permit(url)) is not None:
                return Refused(url, reason)
            if not await self._allowed_by_robots(url):
                return Refused(url, "disallowed by robots.txt")
            try:
                response = await self._raw(url)
            except httpx.HTTPError as exc:
                return Refused(url, f"request failed: {type(exc).__name__}")
            if response.is_redirect and "location" in response.headers:
                url = urljoin(url, response.headers["location"])
                continue
            return Page(
                url=url,
                status=response.status_code,
                text=response.content.decode("utf-8", errors="replace"),
                content_type=response.headers.get("content-type", ""),
            )
        return Refused(url, "too many redirects")
