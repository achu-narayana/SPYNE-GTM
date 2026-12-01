"""Exa web search, for finding public dealer websites (discovery only).

Results are public pages. They are printed for a person to review; nothing found here is
contacted, because the demo only ever emails reserved test domains.
Tested against a fake server; not yet run against a live Exa account.
"""

from typing import Annotated, Any

import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from spyne_gtm.core.http import tls

EXA_URL = "https://api.exa.ai/search"


class ExaError(Exception):
    pass


class ExaResult(BaseModel):
    model_config = ConfigDict(extra="ignore")
    title: str | None = None
    url: str
    published_date: Annotated[str | None, Field(alias="publishedDate")] = None


class ExaClient:
    def __init__(
        self, api_key: SecretStr, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._client = httpx.AsyncClient(
            verify=tls(),
            headers={"x-api-key": api_key.get_secret_value()},
            timeout=30.0,
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def search(self, query: str, *, num_results: int = 10) -> list[ExaResult]:
        payload: dict[str, Any] = {
            "query": query[:300],
            "numResults": min(num_results, 25),
            "type": "auto",
        }
        try:
            response = await self._client.post(EXA_URL, json=payload)
        except httpx.HTTPError as exc:
            raise ExaError(f"search failed: {type(exc).__name__}") from None
        if response.status_code == 429:
            raise ExaError("Exa rate limit or free credit reached")
        if response.status_code >= 400:
            raise ExaError(f"search failed: HTTP {response.status_code}")
        return [ExaResult.model_validate(r) for r in response.json().get("results", [])]
