"""Vector store interface with a local keyword fallback and a Pinecone implementation.

Pinecone uses its integrated inference (the index embeds the text), through plain HTTP so no
SDK is needed. Only approved product claims are stored: no lead or personal data.
Tested against a fake server; not yet run against a live Pinecone account.
"""

import json
import re
from dataclasses import dataclass
from typing import Any, Protocol

import httpx
from pydantic import SecretStr
from rank_bm25 import BM25Okapi

from spyne_gtm.core.http import tls
from spyne_gtm.core.log import get_logger

log = get_logger(__name__)
PINECONE_API = "https://api.pinecone.io"
PINECONE_VERSION = "2025-04"
EMBED_MODEL = "llama-text-embed-v2"


@dataclass(frozen=True)
class Hit:
    id: str
    score: float
    text: str


class VectorStore(Protocol):
    name: str

    async def upsert(self, namespace: str, records: dict[str, str]) -> None: ...

    async def search(self, namespace: str, query: str, k: int) -> list[Hit]: ...


def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.casefold())


class LocalStore:
    """BM25 keyword search in memory. Lexical, not semantic."""

    name = "local-bm25"

    def __init__(self) -> None:
        self._data: dict[str, dict[str, str]] = {}

    async def upsert(self, namespace: str, records: dict[str, str]) -> None:
        self._data.setdefault(namespace, {}).update(records)

    async def search(self, namespace: str, query: str, k: int) -> list[Hit]:
        records = self._data.get(namespace, {})
        if not records:
            return []
        ids = list(records)
        scores = BM25Okapi([_tokens(records[i]) for i in ids]).get_scores(_tokens(query))
        ranked = sorted(zip(ids, scores, strict=True), key=lambda pair: (-pair[1], pair[0]))
        return [Hit(i, float(s), records[i]) for i, s in ranked[:k]]


class PineconeError(Exception):
    pass


class PineconeStore:
    name = "pinecone"

    def __init__(
        self,
        api_key: SecretStr,
        index: str = "spyne-gtm-claims",
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._index = index
        self._client = httpx.AsyncClient(
            verify=tls(),
            headers={
                "Api-Key": api_key.get_secret_value(),
                "X-Pinecone-API-Version": PINECONE_VERSION,
            },
            timeout=30.0,
            transport=transport,
        )
        self._host: str | None = None

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _request(self, method: str, url: str, **kwargs: Any) -> Any:
        try:
            response = await self._client.request(method, url, **kwargs)
        except httpx.HTTPError as exc:
            raise PineconeError(f"{method} {url}: {type(exc).__name__}") from None
        if response.status_code == 404:
            return None
        if response.status_code >= 400:
            raise PineconeError(f"{method} {url}: HTTP {response.status_code}")
        return response.json() if response.content else {}

    async def _ensure_index(self) -> str:
        if self._host is not None:
            return self._host
        info = await self._request("GET", f"{PINECONE_API}/indexes/{self._index}")
        if info is None:
            info = await self._request(
                "POST",
                f"{PINECONE_API}/indexes/create-for-model",
                json={
                    "name": self._index,
                    "cloud": "aws",
                    "region": "us-east-1",  # the only region on the free Starter plan
                    "embed": {"model": EMBED_MODEL, "field_map": {"text": "text"}},
                },
            )
        host = (info or {}).get("host")
        if not host:
            raise PineconeError("index has no host yet; try again in a minute")
        self._host = f"https://{host}"
        return self._host

    async def upsert(self, namespace: str, records: dict[str, str]) -> None:
        host = await self._ensure_index()
        body = "\n".join(json.dumps({"_id": i, "text": t}) for i, t in records.items())
        await self._request(
            "POST",
            f"{host}/records/namespaces/{namespace}/upsert",
            content=body.encode(),
            headers={"Content-Type": "application/x-ndjson"},
        )

    async def search(self, namespace: str, query: str, k: int) -> list[Hit]:
        host = await self._ensure_index()
        result = await self._request(
            "POST",
            f"{host}/records/namespaces/{namespace}/search",
            json={"query": {"inputs": {"text": query}, "top_k": k}, "fields": ["text"]},
        )
        hits = ((result or {}).get("result") or {}).get("hits", [])
        return [
            Hit(
                str(h["_id"]), float(h.get("_score", 0.0)), str(h.get("fields", {}).get("text", ""))
            )
            for h in hits
        ]


async def select_claims(
    store: VectorStore, claims: dict[str, str], query: str, k: int = 3
) -> dict[str, str]:
    """The k claims closest to the query; all claims if retrieval fails."""
    try:
        hits = await store.search("claims", query, k)
    except PineconeError as exc:
        log.warning("memory.search_failed", store=store.name, error=str(exc))
        return claims
    chosen = {h.id: claims[h.id] for h in hits if h.id in claims}
    return chosen or claims
