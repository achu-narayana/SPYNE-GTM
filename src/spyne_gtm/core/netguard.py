"""Block requests to private, loopback and link-local addresses.

Crawled pages are untrusted and can link or redirect into the local network.
The check resolves a name before it is used, which does not defeat DNS rebinding.
Run the service where it cannot reach sensitive internal hosts.
"""

import asyncio
import ipaddress
import socket
import time
from collections.abc import Awaitable, Callable

from spyne_gtm.core.urls import normalize_domain

Resolver = Callable[[str], Awaitable[list[str]]]


async def system_resolver(host: str) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


class NetworkPolicy:
    def __init__(self, resolver: Resolver = system_resolver, *, ttl_seconds: float = 300) -> None:
        self._resolver = resolver
        self._ttl = ttl_seconds
        self._cache: dict[str, tuple[float, bool]] = {}

    async def is_public(self, host: str) -> bool:
        """True only if the name is a public domain and every address it has is global."""
        host = host.strip().rstrip(".").lower()
        try:
            normalize_domain(host)
        except ValueError:
            return False
        cached = self._cache.get(host)
        if cached is not None and cached[0] > time.monotonic():
            return cached[1]
        try:
            addresses = await self._resolver(host)
        except OSError:
            return False  # not cached: resolution failures are often temporary
        public = bool(addresses) and all(
            ipaddress.ip_address(address.partition("%")[0]).is_global for address in addresses
        )
        self._cache[host] = (time.monotonic() + self._ttl, public)
        return public
