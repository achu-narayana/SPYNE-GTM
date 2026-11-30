"""Typed form of ``config/llm.yaml``."""

from pathlib import Path
from typing import Literal, Self

from pydantic import Field, SecretStr, model_validator

from spyne_gtm.core.config import (
    AppConfig,
    NonNegativeInt,
    PositiveFloat,
    PositiveInt,
    Secrets,
    Strict,
    read_yaml,
)


class Limits(Strict):
    """A missing value means no limit is enforced on this side."""

    requests_per_minute: PositiveInt | None = None
    requests_per_day: PositiveInt | None = None
    tokens_per_minute: PositiveInt | None = None
    tokens_per_day: PositiveInt | None = None


class Provider(Strict):
    enabled: bool = True
    base_url: str | None = None
    #: Name of a field in :class:`Secrets` holding the address, for self-hosted servers.
    base_url_from: str | None = None
    #: Name of a field in :class:`Secrets` holding the key. ``None`` means no key is needed.
    api_key: str | None = None
    shared_limits: bool = False
    limits: Limits = Field(default_factory=Limits)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if (self.base_url is None) == (self.base_url_from is None):
            raise ValueError("set exactly one of base_url and base_url_from")
        for name in (self.api_key, self.base_url_from):
            if name is not None and name not in Secrets.model_fields:
                raise ValueError(f"unknown secret name: {name}")
        return self


class Candidate(Strict):
    provider: str
    model: str
    #: Overrides the route-wide output cap. Reasoning models spend part of it thinking.
    max_output_tokens: PositiveInt | None = None
    #: For reasoning models such as gpt-oss: "low" keeps thinking short and answers fast.
    reasoning_effort: Literal["low", "medium", "high"] | None = None


class LLMRoutes(Strict):
    max_output_tokens: PositiveInt = 1500
    timeout_seconds: PositiveFloat = 60.0
    max_wait_seconds: NonNegativeInt = 65
    cache_ttl_seconds: NonNegativeInt = 604800
    providers: dict[str, Provider]
    routes: dict[str, list[Candidate]]

    @model_validator(mode="after")
    def _known_providers(self) -> Self:
        for task, candidates in self.routes.items():
            for candidate in candidates:
                if candidate.provider not in self.providers:
                    raise ValueError(f"route {task}: unknown provider {candidate.provider}")
                # This project runs on free tiers only. OpenRouter bills any model id that
                # is not a ":free" variant, so those are refused outright.
                if candidate.provider == "openrouter" and not candidate.model.endswith(":free"):
                    raise ValueError(
                        f"route {task}: OpenRouter model {candidate.model} is not a free model"
                    )
        return self


class Endpoint(Strict):
    """A provider that can be called now: it is enabled and has what it needs."""

    base_url: str
    api_key: SecretStr


def resolve_endpoint(provider: Provider, secrets: Secrets) -> Endpoint | None:
    if not provider.enabled:
        return None
    base_url = provider.base_url
    if provider.base_url_from is not None:
        base_url = getattr(secrets, provider.base_url_from)
    key: SecretStr | None = SecretStr("not-needed")
    if provider.api_key is not None:
        key = getattr(secrets, provider.api_key)
    if not base_url or key is None:
        return None
    return Endpoint(base_url=base_url, api_key=key)


def load_llm_routes(config: AppConfig, config_dir: Path | None = None) -> LLMRoutes:
    return read_yaml((config_dir or config.root / "config") / "llm.yaml", LLMRoutes)
