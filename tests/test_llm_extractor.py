"""The real Crawl4AI strategy runs; only the provider call is replaced."""

import json
from typing import Any

import litellm
import pytest
from pydantic import SecretStr

from spyne_gtm.core.cache import ContentCache
from spyne_gtm.core.config import AppConfig
from spyne_gtm.core.storage import Database
from spyne_gtm.extractors.llm_extractor import (
    DEALER_INSTRUCTION,
    DealerPageData,
    LLMExtractor,
    LLMOutcome,
    LLMStatus,
)

KEY = SecretStr("test-key-not-real")
GOOD = json.dumps([{"dealership_name": "Test Motors", "inventory_count": 12}])


class Provider:
    def __init__(self, *replies: str | Exception) -> None:
        self.replies = list(replies)
        self.requests: list[dict[str, Any]] = []

    async def __call__(self, **request: Any) -> Any:
        self.requests.append(request)
        reply = self.replies[min(len(self.requests), len(self.replies)) - 1]
        if isinstance(reply, Exception):
            raise reply
        return litellm.ModelResponse(
            choices=[{"message": {"role": "assistant", "content": f"<blocks>{reply}</blocks>"}}],
            usage={"prompt_tokens": 1000, "completion_tokens": 100, "total_tokens": 1100},
        )


def install(monkeypatch: pytest.MonkeyPatch, *replies: str | Exception) -> Provider:
    provider = Provider(*replies)
    monkeypatch.setattr(litellm, "acompletion", provider)
    return provider


async def run(extractor: LLMExtractor, text: str = "Test Motors, 12 cars") -> LLMOutcome[Any]:
    return await extractor.extract(
        text, DealerPageData, DEALER_INSTRUCTION, url="https://dealer.test/"
    )


async def test_success_request_shape_and_cost(
    monkeypatch: pytest.MonkeyPatch, config: AppConfig
) -> None:
    provider = install(monkeypatch, GOOD)
    extractor = LLMExtractor(config.settings.llm, KEY)
    outcome = await run(extractor)
    assert outcome.status is LLMStatus.OK
    assert outcome.data == DealerPageData(dealership_name="Test Motors", inventory_count=12)
    (request,) = provider.requests
    assert request["model"] == "anthropic/claude-opus-5-5"
    assert request["max_tokens"] == 16000
    assert "temperature" not in request
    assert "Test Motors, 12 cars" in request["messages"][0]["content"]
    assert outcome.cost_usd == pytest.approx((1000 * 4 + 100 * 20) / 1e6)
    assert extractor.spent_usd == pytest.approx(outcome.cost_usd)


async def test_invalid_output_is_retried_once(
    monkeypatch: pytest.MonkeyPatch, config: AppConfig
) -> None:
    bad = json.dumps([{"inventory_count": "many"}])
    provider = install(monkeypatch, bad, GOOD)
    outcome = await run(LLMExtractor(config.settings.llm, KEY))
    assert outcome.status is LLMStatus.OK
    assert "inventory_count" in provider.requests[1]["messages"][0]["content"]
    assert outcome.cost_usd == pytest.approx(2 * 0.006)


@pytest.mark.parametrize("reply", ["not json at all", '[{"unrelated": 1}]'])
async def test_unusable_output_fails_after_two_calls(
    monkeypatch: pytest.MonkeyPatch, config: AppConfig, reply: str
) -> None:
    provider = install(monkeypatch, reply)
    outcome = await run(LLMExtractor(config.settings.llm, KEY))
    assert outcome.status is LLMStatus.INVALID
    assert outcome.data is None
    assert len(provider.requests) == 2


async def test_provider_error_costs_nothing(
    monkeypatch: pytest.MonkeyPatch, config: AppConfig
) -> None:
    provider = install(monkeypatch, ConnectionError("down"))
    extractor = LLMExtractor(config.settings.llm, KEY)
    outcome = await run(extractor)
    assert outcome.status is LLMStatus.ERROR
    assert "down" in outcome.reason
    assert extractor.spent_usd == pytest.approx(0)
    assert len(provider.requests) == 1


async def test_results_are_cached_by_content(
    monkeypatch: pytest.MonkeyPatch, config: AppConfig, database: Database
) -> None:
    provider = install(monkeypatch, GOOD)
    cache = ContentCache(database)
    await run(LLMExtractor(config.settings.llm, KEY, cache))
    # A cached result needs no key or budget.
    cached = await run(LLMExtractor(config.settings.llm, None, cache))
    assert cached.status is LLMStatus.CACHED
    assert cached.data is not None
    assert len(provider.requests) == 1
    await run(LLMExtractor(config.settings.llm, KEY, cache), "different page")
    assert len(provider.requests) == 2


async def test_spend_cap_blocks_the_call(
    monkeypatch: pytest.MonkeyPatch, config: AppConfig
) -> None:
    provider = install(monkeypatch, GOOD)
    settings = config.settings.llm.model_copy(update={"max_spend_usd_per_run": 0.01})
    outcome = await run(LLMExtractor(settings, KEY))
    assert outcome.status is LLMStatus.OVER_BUDGET
    assert provider.requests == []


@pytest.mark.parametrize(
    ("update", "key"),
    [({"enabled": False}, KEY), ({}, None), ({"provider": "other/model"}, KEY)],
)
async def test_unavailable(
    monkeypatch: pytest.MonkeyPatch,
    config: AppConfig,
    update: dict[str, object],
    key: SecretStr | None,
) -> None:
    provider = install(monkeypatch, GOOD)
    outcome = await run(LLMExtractor(config.settings.llm.model_copy(update=update), key))
    assert outcome.status is LLMStatus.UNAVAILABLE
    assert provider.requests == []


async def test_long_content_is_truncated(
    monkeypatch: pytest.MonkeyPatch, config: AppConfig
) -> None:
    provider = install(monkeypatch, GOOD)
    settings = config.settings.llm.model_copy(update={"max_input_chars": 100})
    await run(LLMExtractor(settings, KEY), "a" * 100 + "TAIL-MARKER")
    assert "TAIL-MARKER" not in provider.requests[0]["messages"][0]["content"]
