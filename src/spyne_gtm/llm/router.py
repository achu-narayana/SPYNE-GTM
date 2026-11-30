"""Sends one structured request to the first model that can answer it well.

Models get no tools: they receive text and must return data that passes a schema.
Importing this module loads LangChain, which takes a few seconds.
"""

import asyncio
import json
import os
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Generic, Protocol, TypeVar

import httpx
import openai
from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langchain_openai import ChatOpenAI
from pydantic import BaseModel, ValidationError

from spyne_gtm.core.cache import ContentCache, llm_key
from spyne_gtm.core.config import Secrets
from spyne_gtm.core.log import get_logger
from spyne_gtm.llm.quota import QuotaTracker, Refused
from spyne_gtm.llm.settings import Candidate, Endpoint, LLMRoutes, resolve_endpoint

# Prompts must only reach the configured providers and tracer, never LangSmith.
os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"

log = get_logger(__name__)

T = TypeVar("T", bound=BaseModel)
_CACHE_NAMESPACE = "llm"
_FENCE = re.compile(r"^```[a-zA-Z]*\s*|\s*```$")
#: Pause after a 429 without a usable Retry-After, and after server errors.
_RATE_LIMIT_PAUSE = 60.0
_ERROR_PAUSE = 30.0
_BAD_KEY_PAUSE = 3600.0


class Status(StrEnum):
    OK = "ok"
    #: No configured provider has a key, or the task has no route.
    UNAVAILABLE = "unavailable"
    #: Every usable model is out of allowance or cooling down.
    EXHAUSTED = "exhausted"
    #: Models answered, but never with data that passed the schema.
    INVALID = "invalid"
    ERROR = "error"


@dataclass(frozen=True)
class Outcome(Generic[T]):
    status: Status
    value: T | None = None
    model: str | None = None
    cached: bool = False
    attempts: tuple[str, ...] = field(default=())


class ChatClient(Protocol):
    async def ainvoke(
        self, input: list[BaseMessage], config: RunnableConfig | None = None
    ) -> BaseMessage: ...


ClientFactory = Callable[[Candidate, Endpoint, LLMRoutes], ChatClient]


def openai_client(
    candidate: Candidate,
    endpoint: Endpoint,
    routes: LLMRoutes,
    *,
    http_client: httpx.AsyncClient | None = None,
) -> ChatClient:
    extra: dict[str, Any] = {}
    if candidate.reasoning_effort is not None:
        extra["reasoning_effort"] = candidate.reasoning_effort
    chat = ChatOpenAI(
        model=candidate.model,
        base_url=endpoint.base_url,
        api_key=endpoint.api_key,
        # Retries are the router's job, so that each attempt is counted.
        max_retries=0,
        timeout=routes.timeout_seconds,
        max_completion_tokens=candidate.max_output_tokens or routes.max_output_tokens,
        temperature=0.2,
        http_async_client=http_client,
        **extra,
    )
    client: Any = chat.bind(response_format={"type": "json_object"})
    return client  # type: ignore[no-any-return]


def parse_json(text: str, schema: type[T]) -> T:
    """Read one JSON object, tolerating code fences and text around it."""
    cleaned = _FENCE.sub("", text.strip())
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start < 0 or end < start:
        raise ValueError("no JSON object in the reply")
    return schema.model_validate(json.loads(cleaned[start : end + 1]))


def estimate_tokens(*texts: str) -> int:
    return sum(len(text) for text in texts) // 4 + 1


def _retry_after(error: openai.APIStatusError) -> float:
    try:
        return max(1.0, float(error.response.headers.get("retry-after", "")))
    except ValueError:
        return _RATE_LIMIT_PAUSE


def _text_of(message: BaseMessage) -> str:
    content = message.content
    if isinstance(content, str):
        return content
    return "".join(
        str(part.get("text", "")) if isinstance(part, dict) else str(part) for part in content
    )


def _tokens_of(message: BaseMessage) -> int | None:
    usage = getattr(message, "usage_metadata", None)
    return int(usage["total_tokens"]) if usage else None


class LLMRouter:
    def __init__(
        self,
        routes: LLMRoutes,
        secrets: Secrets,
        quota: QuotaTracker,
        cache: ContentCache,
        *,
        client_factory: ClientFactory = openai_client,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        run_config: RunnableConfig | None = None,
        max_calls: int | None = None,
    ) -> None:
        self.routes = routes
        self._secrets = secrets
        self._quota = quota
        self._cache = cache
        self._factory = client_factory
        self._sleep = sleep
        #: Callbacks for tracing are passed to every call through this.
        self.run_config = run_config
        #: Hard ceiling on model calls for this router's lifetime (one run).
        self.max_calls = max_calls
        self.calls = 0

    def usable(self, task: str) -> list[tuple[Candidate, Endpoint]]:
        result = []
        for candidate in self.routes.routes.get(task, []):
            endpoint = resolve_endpoint(self.routes.providers[candidate.provider], self._secrets)
            if endpoint is not None:
                result.append((candidate, endpoint))
        return result

    async def complete(
        self, task: str, system: str, user: str, schema: type[T], *, prompt_version: str = "1"
    ) -> Outcome[T]:
        candidates = self.usable(task)
        if not candidates:
            return Outcome(Status.UNAVAILABLE)
        json_schema = schema.model_json_schema()
        key = llm_key(
            content=f"{system}\n\x00\n{user}",
            schema=json_schema,
            prompt_version=prompt_version,
            model=f"route:{task}:" + ",".join(c.model for c, _ in candidates),
        )
        if (hit := await self._cache.get(key)) is not None:
            try:
                return Outcome(Status.OK, parse_json(hit.value, schema), cached=True)
            except (ValueError, ValidationError):
                await self._cache.delete(key)
        full_system = (
            f"{system}\n\nReply with one JSON object only, matching this JSON schema:\n"
            f"{json.dumps(json_schema, separators=(',', ':'))}"
        )
        attempts: list[str] = []
        waited = False
        while True:
            waits: list[float] = []
            saw_invalid = saw_error = False
            for candidate, endpoint in candidates:
                result = await self._try(candidate, endpoint, full_system, user, schema)
                name = f"{candidate.provider}/{candidate.model}"
                if isinstance(result, Refused):
                    waits.append(result.retry_after)
                    attempts.append(f"{name}: {result.reason}")
                elif isinstance(result, str):
                    saw_invalid |= result == "invalid"
                    saw_error |= result != "invalid"
                    attempts.append(f"{name}: {result}")
                else:
                    await self._cache.set(
                        key,
                        result.model_dump_json(),
                        namespace=_CACHE_NAMESPACE,
                        ttl_seconds=self.routes.cache_ttl_seconds,
                    )
                    return Outcome(Status.OK, result, model=name, attempts=tuple(attempts))
            # Only short pauses are worth sitting out, and only once.
            if (
                not waited
                and waits
                and not (saw_invalid or saw_error)
                and min(waits) <= self.routes.max_wait_seconds
            ):
                waited = True
                await self._sleep(min(waits) + 0.5)
                continue
            if saw_invalid:
                status = Status.INVALID
            elif saw_error:
                status = Status.ERROR
            else:
                status = Status.EXHAUSTED
            log.warning("llm.no_answer", task=task, status=status.value, attempts=attempts)
            return Outcome(status, attempts=tuple(attempts))

    async def _try(
        self,
        candidate: Candidate,
        endpoint: Endpoint,
        system: str,
        user: str,
        schema: type[T],
    ) -> T | Refused | str:
        """One model, with a single chance to repair an invalid answer."""
        provider = self.routes.providers[candidate.provider]
        client = self._factory(candidate, endpoint, self.routes)
        messages: list[BaseMessage] = [SystemMessage(system), HumanMessage(user)]
        for _ in range(2):
            # Output length is unknown beforehand, so half the maximum is assumed.
            estimate = (
                estimate_tokens(*(_text_of(m) for m in messages))
                + self.routes.max_output_tokens // 2
            )
            if self.max_calls is not None and self.calls >= self.max_calls:
                return Refused("run budget of model calls reached", float("inf"))
            slot = await self._quota.reserve(
                candidate.provider,
                candidate.model,
                limits=provider.limits,
                tokens=estimate,
                shared=provider.shared_limits,
            )
            if isinstance(slot, Refused):
                return slot
            self.calls += 1
            try:
                reply = await client.ainvoke(messages, config=self.run_config)
            except openai.RateLimitError as error:
                await self._quota.settle(slot, ok=False)
                pause = _retry_after(error)
                await self._pause(candidate, pause)
                return Refused("rate limited by the provider", pause)
            except (openai.AuthenticationError, openai.PermissionDeniedError):
                await self._quota.settle(slot, ok=False)
                await self._pause(candidate, _BAD_KEY_PAUSE)
                return "key refused"
            except openai.APIStatusError as error:
                await self._quota.settle(slot, ok=False)
                if error.status_code >= 500:
                    await self._pause(candidate, _ERROR_PAUSE)
                return f"HTTP {error.status_code}"
            except (openai.APIError, httpx.HTTPError, TimeoutError) as error:
                await self._quota.settle(slot, ok=False)
                return type(error).__name__
            await self._quota.settle(slot, ok=True, tokens=_tokens_of(reply))
            text = _text_of(reply)
            try:
                return parse_json(text, schema)
            except (ValueError, ValidationError) as error:
                problem = str(error)[:600]
            messages = [
                *messages[:2],
                HumanMessage(
                    "Your last reply was rejected. Send the corrected JSON object only.\n"
                    f"Problem: {problem}"
                ),
            ]
        return "invalid"

    async def _pause(self, candidate: Candidate, seconds: float) -> None:
        provider = self.routes.providers[candidate.provider]
        await self._quota.cool_down(
            candidate.provider, candidate.model, seconds, shared=provider.shared_limits
        )
