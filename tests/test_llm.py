"""Model router and quota tracking. Nothing here touches the network."""

import json
from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx
import pytest
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.runnables import RunnableConfig
from pydantic import BaseModel, SecretStr

from spyne_gtm.core.cache import ContentCache
from spyne_gtm.core.config import AppConfig
from spyne_gtm.core.log import redact
from spyne_gtm.core.storage import Database
from spyne_gtm.llm.quota import QuotaTracker, Refused, Reservation
from spyne_gtm.llm.router import ChatClient, LLMRouter, Status, openai_client, parse_json
from spyne_gtm.llm.settings import Candidate, Endpoint, Limits, LLMRoutes, load_llm_routes


class Answer(BaseModel):
    label: str


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
async def quota_db(config: AppConfig) -> AsyncIterator[Database]:
    # Importing the quota module registered its tables before the schema is made.
    async with Database(config.settings.database_url) as db:
        yield db


def routes(**limits: int) -> LLMRoutes:
    return LLMRoutes.model_validate(
        {
            "providers": {
                "a": {
                    "base_url": "https://a.invalid/v1",
                    "api_key": "groq_api_key",
                    "limits": limits,
                },
                "b": {"base_url": "https://b.invalid/v1", "api_key": "gemini_api_key"},
            },
            "routes": {
                "classify": [{"provider": "a", "model": "m1"}, {"provider": "b", "model": "m2"}]
            },
        }
    )


class Scripted:
    """Replies per model, taken in order."""

    def __init__(self, **replies: list[str]) -> None:
        self._replies: dict[str, Iterator[str]] = {k: iter(v) for k, v in replies.items()}
        self.calls: list[tuple[str, list[BaseMessage]]] = []

    def __call__(self, candidate: Candidate, endpoint: Endpoint, _routes: LLMRoutes) -> ChatClient:
        script = self

        class Client:
            async def ainvoke(
                self, input: list[BaseMessage], config: RunnableConfig | None = None
            ) -> BaseMessage:
                script.calls.append((candidate.model, input))
                return AIMessage(next(script._replies[candidate.model]))

        return Client()


def make_router(
    config: AppConfig,
    database: Database,
    clock: Clock,
    table: LLMRoutes,
    *,
    keys: bool = True,
    **kwargs: Any,
) -> LLMRouter:
    update = {"groq_api_key": SecretStr("k1"), "gemini_api_key": SecretStr("k2")} if keys else {}

    async def sleep(seconds: float) -> None:
        clock.now += seconds

    return LLMRouter(
        table,
        config.secrets.model_copy(update=update),
        QuotaTracker(database, clock=clock),
        ContentCache(database, clock=clock),
        sleep=sleep,
        **kwargs,
    )


def test_shipped_routes_load(config: AppConfig) -> None:
    table = load_llm_routes(config)
    assert {"write", "critique", "classify_reply", "draft_reply"} <= set(table.routes)
    assert table.providers["vllm"].enabled is False


async def test_no_keys_means_unavailable(
    config: AppConfig, quota_db: Database, clock: Clock
) -> None:
    router = make_router(config, quota_db, clock, routes(), keys=False)
    outcome = await router.complete("classify", "s", "u", Answer)
    assert outcome.status is Status.UNAVAILABLE


async def test_valid_answer_is_cached(config: AppConfig, quota_db: Database, clock: Clock) -> None:
    script = Scripted(m1=['```json\n{"label": "yes"}\n```'])
    router = make_router(config, quota_db, clock, routes(), client_factory=script)
    first = await router.complete("classify", "s", "u", Answer)
    second = await router.complete("classify", "s", "u", Answer)
    assert first.value == second.value == Answer(label="yes")
    assert first.model == "a/m1"
    assert second.cached
    assert len(script.calls) == 1


async def test_invalid_answer_gets_one_repair(
    config: AppConfig, quota_db: Database, clock: Clock
) -> None:
    script = Scripted(m1=["not json", json.dumps({"label": "fixed"})])
    router = make_router(config, quota_db, clock, routes(), client_factory=script)
    outcome = await router.complete("classify", "s", "u", Answer)
    assert outcome.value == Answer(label="fixed")
    assert "rejected" in str(script.calls[1][1][-1].content)


async def test_invalid_twice_moves_to_next_model(
    config: AppConfig, quota_db: Database, clock: Clock
) -> None:
    script = Scripted(m1=["{}", "{}"], m2=['{"label": "second"}'])
    router = make_router(config, quota_db, clock, routes(), client_factory=script)
    outcome = await router.complete("classify", "s", "u", Answer)
    assert outcome.model == "b/m2"
    assert outcome.attempts == ("a/m1: invalid",)


async def test_all_invalid(config: AppConfig, quota_db: Database, clock: Clock) -> None:
    script = Scripted(m1=["x", "x"], m2=["x", "x"])
    router = make_router(config, quota_db, clock, routes(), client_factory=script)
    assert (await router.complete("classify", "s", "u", Answer)).status is Status.INVALID


async def test_daily_limit_skips_model(config: AppConfig, quota_db: Database, clock: Clock) -> None:
    script = Scripted(m1=['{"label": "1"}'], m2=['{"label": "2"}'])
    router = make_router(config, quota_db, clock, routes(requests_per_day=1), client_factory=script)
    await router.complete("classify", "s", "first", Answer)
    outcome = await router.complete("classify", "s", "second", Answer)
    assert outcome.model == "b/m2"
    assert "request limit per day" in outcome.attempts[0]


def http_router(
    config: AppConfig,
    database: Database,
    clock: Clock,
    table: LLMRoutes,
    handler: Any,
    clients: list[httpx.AsyncClient],
) -> LLMRouter:
    """Real LangChain client, with the network replaced."""
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    clients.append(client)

    def factory(candidate: Candidate, endpoint: Endpoint, r: LLMRoutes) -> ChatClient:
        return openai_client(candidate, endpoint, r, http_client=client)

    return make_router(config, database, clock, table, client_factory=factory)


def completion(model: str, text: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "x",
            "object": "chat.completion",
            "created": 0,
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": text},
                }
            ],
            "usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10},
        },
    )


async def test_real_client_falls_back_on_429_and_remembers_it(
    config: AppConfig, quota_db: Database, clock: Clock
) -> None:
    seen: list[tuple[str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append((request.url.host, body))
        if request.url.host == "a.invalid":
            return httpx.Response(429, headers={"retry-after": "600"}, json={"error": {}})
        return completion(body["model"], '{"label": "ok"}')

    clients: list[httpx.AsyncClient] = []
    router = http_router(config, quota_db, clock, routes(), handler, clients)
    first = await router.complete("classify", "s", "one", Answer)
    second = await router.complete("classify", "s", "two", Answer)
    await clients[0].aclose()
    assert first.model == second.model == "b/m2"
    assert [host for host, _ in seen] == ["a.invalid", "b.invalid", "b.invalid"]
    assert seen[0][1]["response_format"] == {"type": "json_object"}
    usage = {u.provider: u for u in await QuotaTracker(quota_db, clock=clock).usage_last_day()}
    assert (usage["a"].requests, usage["a"].failed) == (1, 1)
    assert (usage["b"].requests, usage["b"].tokens) == (2, 20)


async def test_refused_key_and_server_error(
    config: AppConfig, quota_db: Database, clock: Clock
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        code = 401 if request.url.host == "a.invalid" else 503
        return httpx.Response(code, json={"error": {"message": "no"}})

    clients: list[httpx.AsyncClient] = []
    router = http_router(config, quota_db, clock, routes(), handler, clients)
    outcome = await router.complete("classify", "s", "u", Answer)
    await clients[0].aclose()
    assert outcome.status is Status.ERROR
    assert outcome.attempts == ("a/m1: key refused", "b/m2: HTTP 503")


async def test_short_limit_is_waited_out(
    config: AppConfig, quota_db: Database, clock: Clock
) -> None:
    table = routes(requests_per_minute=1)
    table.routes["classify"] = table.routes["classify"][:1]
    script = Scripted(m1=['{"label": "1"}', '{"label": "2"}'])
    router = make_router(config, quota_db, clock, table, client_factory=script)
    await router.complete("classify", "s", "first", Answer)
    started = clock.now
    outcome = await router.complete("classify", "s", "second", Answer)
    assert outcome.value == Answer(label="2")
    assert 60 <= clock.now - started <= 62


async def test_long_limit_is_not_waited_out(
    config: AppConfig, quota_db: Database, clock: Clock
) -> None:
    table = routes(requests_per_day=1)
    table.routes["classify"] = table.routes["classify"][:1]
    script = Scripted(m1=['{"label": "1"}'])
    router = make_router(config, quota_db, clock, table, client_factory=script)
    await router.complete("classify", "s", "first", Answer)
    started = clock.now
    outcome = await router.complete("classify", "s", "second", Answer)
    assert outcome.status is Status.EXHAUSTED
    assert clock.now == started


async def test_token_limits_and_shared_allowance(quota_db: Database, clock: Clock) -> None:
    quota = QuotaTracker(quota_db, clock=clock)
    limits = Limits(tokens_per_minute=100)
    first = await quota.reserve("p", "x", limits=limits, tokens=60, shared=True)
    assert isinstance(first, Reservation)
    blocked = await quota.reserve("p", "y", limits=limits, tokens=60, shared=True)
    assert isinstance(blocked, Refused)
    # The real count replaces the estimate.
    await quota.settle(first, ok=True, tokens=10)
    assert isinstance(
        await quota.reserve("p", "y", limits=limits, tokens=60, shared=True), Reservation
    )
    too_big = await quota.reserve("p", "z", limits=limits, tokens=500, shared=False)
    assert isinstance(too_big, Refused)
    assert "larger than" in too_big.reason


def test_parse_json_ignores_surrounding_text() -> None:
    assert parse_json('Sure: {"label": "a"} done', Answer).label == "a"
    with pytest.raises(ValueError, match="no JSON object"):
        parse_json("nothing", Answer)


@pytest.mark.parametrize(
    "secret",
    [
        "gsk_" + "a1B2" * 8,
        "AIza" + "Sy12" * 8,
        "hf_" + "abcd" * 6,
        "pcsk_" + "abcd" * 8,
        "pk-lf-" + "1234abcd-" * 3,
        "sk-or-v1-" + "0f" * 20,
        "crm_" + "AbCd" * 8,
    ],
)
def test_new_key_formats_are_hidden(secret: str) -> None:
    assert secret not in redact(f"failed with key {secret} today")


def test_paid_openrouter_models_are_refused() -> None:
    with pytest.raises(ValueError, match="not a free model"):
        LLMRoutes.model_validate(
            {
                "providers": {"openrouter": {"base_url": "https://openrouter.ai/api/v1"}},
                "routes": {"write": [{"provider": "openrouter", "model": "openai/gpt-5"}]},
            }
        )


def test_new_google_key_format_is_hidden() -> None:
    key = "AQ." + "Ab_cD-12" * 6
    assert key not in redact(f"Gemini key {key} rejected")
