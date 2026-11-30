"""TTL cache for fetched pages (keyed by URL) and LLM results (keyed by content)."""

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import delete

from spyne_gtm.core.models import content_hash, utcnow
from spyne_gtm.core.storage import CacheRow, Database
from spyne_gtm.core.urls import normalize_url

URL_NAMESPACE = "url"
LLM_NAMESPACE = "llm"


@dataclass(frozen=True)
class CacheHit:
    value: str
    content_hash: str
    created_at: float


def make_key(namespace: str, parts: Mapping[str, Any]) -> str:
    """Stable key for JSON-serializable parts. Non-serializable parts raise ``TypeError``."""
    canonical = json.dumps(parts, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return content_hash(f"{namespace}\n{canonical}")


def url_key(url: str, params: Mapping[str, Any] | None = None) -> str:
    return make_key(URL_NAMESPACE, {"url": normalize_url(url), "params": dict(params or {})})


def llm_key(*, content: str, schema: Mapping[str, Any], prompt_version: str, model: str) -> str:
    return make_key(
        LLM_NAMESPACE,
        {
            "content_hash": content_hash(content),
            "schema": dict(schema),
            "prompt_version": prompt_version,
            "model": model,
        },
    )


class ContentCache:
    def __init__(
        self, database: Database, *, clock: Callable[[], float] = lambda: utcnow().timestamp()
    ) -> None:
        self._db = database
        self._clock = clock

    async def get(self, key: str) -> CacheHit | None:
        async with self._db.read() as session:
            row = await session.get(CacheRow, key)
        if row is None or row.expires_at <= self._clock():
            return None
        return CacheHit(row.value, row.content_hash, row.created_at)

    async def set(self, key: str, value: str, *, namespace: str, ttl_seconds: float) -> None:
        """Store a value. A TTL of zero or less disables caching."""
        if ttl_seconds <= 0:
            return
        now = self._clock()
        async with self._db.write() as session:
            await session.merge(
                CacheRow(
                    key=key,
                    namespace=namespace,
                    content_hash=content_hash(value),
                    created_at=now,
                    expires_at=now + ttl_seconds,
                    value=value,
                )
            )

    async def delete(self, key: str) -> None:
        async with self._db.write() as session:
            await session.execute(delete(CacheRow).where(CacheRow.key == key))
