"""Typed configuration: YAML files in ``config/`` plus secrets from the environment.

Unknown keys are rejected so that a typo cannot silently change behaviour.
"""

import copy
import os
from pathlib import Path
from typing import Annotated, Any, Literal, Self, TypeVar

import yaml
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from spyne_gtm.core.models import CompanyType, SourceType

#: Sources whose terms-of-service risk cannot be configured below "high".
HIGH_RISK_SOURCES = frozenset(
    {SourceType.LINKEDIN, SourceType.INSTAGRAM, SourceType.FACEBOOK, SourceType.TWITTER}
)
CONTACT_PLACEHOLDER = "CONTACT-NOT-SET"
_SQLITE_PREFIX = "sqlite+aiosqlite:///"

PositiveInt = Annotated[int, Field(gt=0)]
PositiveFloat = Annotated[float, Field(gt=0)]
NonNegativeInt = Annotated[int, Field(ge=0)]
M = TypeVar("M", bound=BaseModel)


class ConfigError(Exception):
    """A configuration file is missing or invalid."""


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LoggingSettings(Strict):
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    json_output: bool = Field(default=True, alias="json")


class LLMSettings(Strict):
    enabled: bool = True
    provider: str = "anthropic/claude-opus-5-5"
    max_tokens: PositiveInt = 16000
    max_spend_usd_per_run: Annotated[float, Field(ge=0)] = 5.0
    max_input_chars: PositiveInt = 40000
    prices: dict[str, tuple[Annotated[float, Field(ge=0)], Annotated[float, Field(ge=0)]]] = Field(
        default_factory=dict
    )


class ProxySettings(Strict):
    enabled: bool = False


class CacheSettings(Strict):
    url_ttl_seconds: NonNegativeInt = 86400
    llm_ttl_seconds: NonNegativeInt = 2592000


class RetentionDays(Strict):
    raw_documents: PositiveInt = 30
    signals: PositiveInt = 365
    contacts: PositiveInt = 180
    companies: PositiveInt = 365
    jobs: PositiveInt = 90
    purge_on_start: bool = True


class CrawlSettings(Strict):
    concurrency: PositiveInt = 5
    max_depth: NonNegativeInt = 2
    max_pages_per_domain: PositiveInt = 40
    vdp_sample_size: PositiveInt = 5
    page_timeout_ms: PositiveInt = 60000
    scroll_delay_seconds: PositiveFloat = 1.0
    scroll_max_steps: PositiveInt = 30
    settle_seconds: Annotated[float, Field(ge=0)] = 0.5
    profile_dir: Path | None = None


class PlaywrightSettings(Strict):
    """The fallback browser waits and scrolls more patiently than the first pass."""

    enabled: bool = True
    network_idle_ms: NonNegativeInt = 10000
    scroll_delay_seconds: PositiveFloat = 2.0
    scroll_max_steps: PositiveInt = 40


class StealthSettings(Strict):
    domains: list[str] = Field(default_factory=list)


class AgentReachSettings(Strict):
    timeout_seconds: PositiveFloat = 60.0
    burner_channels: list[SourceType] = Field(default_factory=list)


class ComplianceSettings(Strict):
    domain_blocklist: list[str] = Field(default_factory=list)
    domain_allowlist: list[str] = Field(default_factory=list)
    do_not_contact_file: Path | None = None
    generic_mailboxes: list[str] = Field(default_factory=list)


class Settings(Strict):
    user_agent: str
    # repr is off because a Postgres URL carries a password.
    database_url: str = Field(default=f"{_SQLITE_PREFIX}data/gtm.db", repr=False)
    logging: LoggingSettings = Field(default_factory=LoggingSettings)
    llm: LLMSettings = Field(default_factory=LLMSettings)
    proxy: ProxySettings = Field(default_factory=ProxySettings)
    cache: CacheSettings = Field(default_factory=CacheSettings)
    retention_days: RetentionDays = Field(default_factory=RetentionDays)
    crawl: CrawlSettings = Field(default_factory=CrawlSettings)
    playwright: PlaywrightSettings = Field(default_factory=PlaywrightSettings)
    stealth: StealthSettings = Field(default_factory=StealthSettings)
    agent_reach: AgentReachSettings = Field(default_factory=AgentReachSettings)
    compliance: ComplianceSettings = Field(default_factory=ComplianceSettings)


class SourceRule(Strict):
    enabled: bool
    tos_risk: Literal["low", "medium", "high"]
    respect_robots: bool = True
    experimental: bool = False


class SourcesConfig(Strict):
    sources: dict[SourceType, SourceRule]

    @model_validator(mode="after")
    def _check(self) -> Self:
        if missing := set(SourceType) - set(self.sources):
            raise ValueError(f"sources missing: {', '.join(sorted(missing))}")
        for source in HIGH_RISK_SOURCES:
            if self.sources[source].tos_risk != "high":
                raise ValueError(f"{source} must have tos_risk: high")
        return self


class SignalKeywords(Strict):
    hiring_titles: list[str] = Field(default_factory=list)
    expansion_phrases: list[str] = Field(default_factory=list)
    funding_phrases: list[str] = Field(default_factory=list)
    pain_phrases: list[str] = Field(default_factory=list)


class IcpConfig(Strict):
    entities: dict[CompanyType, list[str]]
    geographies: list[str] = Field(default_factory=list)
    signals: SignalKeywords = Field(default_factory=SignalKeywords)
    competitors: list[str] = Field(default_factory=list)
    photo_vendors: list[str] = Field(default_factory=list)


class RatePolicy(Strict):
    requests_per_minute: PositiveFloat
    burst: PositiveInt
    jitter_seconds: tuple[Annotated[float, Field(ge=0)], Annotated[float, Field(ge=0)]]
    max_retries: NonNegativeInt
    backoff_base_seconds: PositiveFloat
    backoff_max_seconds: PositiveFloat
    breaker_failure_threshold: PositiveInt
    breaker_block_threshold: PositiveInt
    breaker_cooldown_seconds: PositiveFloat

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.jitter_seconds[0] > self.jitter_seconds[1]:
            raise ValueError("jitter_seconds must be [min, max]")
        return self


class RateOverride(Strict):
    requests_per_minute: PositiveFloat | None = None
    burst: PositiveInt | None = None
    jitter_seconds: tuple[float, float] | None = None
    max_retries: NonNegativeInt | None = None
    backoff_base_seconds: PositiveFloat | None = None
    backoff_max_seconds: PositiveFloat | None = None
    breaker_failure_threshold: PositiveInt | None = None
    breaker_block_threshold: PositiveInt | None = None
    breaker_cooldown_seconds: PositiveFloat | None = None


class RateLimitsConfig(Strict):
    default: RatePolicy
    domains: dict[str, RateOverride] = Field(default_factory=dict)
    sources: dict[SourceType, RateOverride] = Field(default_factory=dict)

    def policy_for(self, domain: str, source: SourceType) -> RatePolicy:
        """Default policy, overridden by the source, then by the domain."""
        merged: dict[str, Any] = self.default.model_dump()
        for override in (self.sources.get(source), self.domains.get(domain)):
            if override is not None:
                merged.update(override.model_dump(exclude_none=True))
        return RatePolicy.model_validate(merged)


class Secrets(BaseSettings):
    """Values read from the environment or ``.env``. Never written to YAML or logs."""

    model_config = SettingsConfigDict(extra="ignore", env_ignore_empty=True)

    anthropic_api_key: SecretStr | None = Field(default=None, validation_alias="ANTHROPIC_API_KEY")
    proxy_url: SecretStr | None = Field(default=None, validation_alias="GTM_PROXY_URL")
    database_url: SecretStr | None = Field(default=None, validation_alias="GTM_DATABASE_URL")
    user_agent: str | None = Field(default=None, validation_alias="GTM_USER_AGENT")
    llm_provider: str | None = Field(default=None, validation_alias="GTM_LLM_PROVIDER")
    log_level: str | None = Field(default=None, validation_alias="GTM_LOG_LEVEL")
    # Agent layer. Each is optional; the matching feature is off without it.
    groq_api_key: SecretStr | None = Field(default=None, validation_alias="GROQ_API_KEY")
    openrouter_api_key: SecretStr | None = Field(
        default=None, validation_alias="OPENROUTER_API_KEY"
    )
    gemini_api_key: SecretStr | None = Field(default=None, validation_alias="GEMINI_API_KEY")
    hf_token: SecretStr | None = Field(default=None, validation_alias="HF_TOKEN")
    exa_api_key: SecretStr | None = Field(default=None, validation_alias="EXA_API_KEY")
    pinecone_api_key: SecretStr | None = Field(default=None, validation_alias="PINECONE_API_KEY")
    langfuse_public_key: SecretStr | None = Field(
        default=None, validation_alias="LANGFUSE_PUBLIC_KEY"
    )
    langfuse_secret_key: SecretStr | None = Field(
        default=None, validation_alias="LANGFUSE_SECRET_KEY"
    )
    langfuse_host: str | None = Field(default=None, validation_alias="LANGFUSE_HOST")
    crm_api_key: SecretStr | None = Field(default=None, validation_alias="CRM_API_KEY")
    crm_base_url: str | None = Field(default=None, validation_alias="CRM_BASE_URL")
    vllm_base_url: str | None = Field(default=None, validation_alias="GTM_VLLM_BASE_URL")
    alert_webhook_url: SecretStr | None = Field(
        default=None, validation_alias="GTM_ALERT_WEBHOOK_URL"
    )
    # Test delivery through a real mailbox (e.g. Gmail with an app password).
    delivery_mode: str | None = Field(default=None, validation_alias="GTM_DELIVERY_MODE")
    smtp_host: str | None = Field(default=None, validation_alias="GTM_SMTP_HOST")
    smtp_port: int | None = Field(default=None, validation_alias="GTM_SMTP_PORT")
    smtp_user: str | None = Field(default=None, validation_alias="GTM_SMTP_USER")
    smtp_password: SecretStr | None = Field(default=None, validation_alias="GTM_SMTP_PASSWORD")
    imap_host: str | None = Field(default=None, validation_alias="GTM_IMAP_HOST")
    test_inbox: str | None = Field(default=None, validation_alias="GTM_TEST_INBOX")
    # Sign-in for a deployed platform (gtm serve --host 0.0.0.0 requires it).
    app_password: SecretStr | None = Field(default=None, validation_alias="GTM_APP_PASSWORD")
    session_secret: SecretStr | None = Field(default=None, validation_alias="GTM_SESSION_SECRET")


class Fingerprint(Strict):
    """How to recognise a technology. ``verified`` means checked against a real page."""

    name: str
    category: Literal["cms", "dealer_platform", "photo_vendor", "spin_360", "video", "analytics"]
    hosts: list[str] = Field(default_factory=list)
    url_contains: list[str] = Field(default_factory=list)
    html_contains: list[str] = Field(default_factory=list)
    verified: bool = False

    @model_validator(mode="after")
    def _has_pattern(self) -> Self:
        patterns = [*self.hosts, *self.url_contains, *self.html_contains]
        if not patterns or any(not p.strip() for p in patterns):
            raise ValueError(f"{self.name}: patterns must be present and non-blank")
        return self


class FingerprintConfig(Strict):
    fingerprints: list[Fingerprint] = Field(default_factory=list)


class AppConfig(Strict):
    root: Path
    settings: Settings
    sources: SourcesConfig
    icp: IcpConfig
    rate_limits: RateLimitsConfig
    fingerprints: FingerprintConfig
    secrets: Secrets

    @property
    def has_contact_in_user_agent(self) -> bool:
        return CONTACT_PLACEHOLDER not in self.settings.user_agent


_YAML_CACHE: dict[Path, tuple[float, Any]] = {}
_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)  # the C parser when available


def _parse_yaml(path: Path) -> Any:
    """Parsed YAML, re-read only when the file changes (config is loaded per request)."""
    stamp = path.stat().st_mtime_ns
    cached = _YAML_CACHE.get(path)
    if cached is not None and cached[0] == stamp:
        return copy.deepcopy(cached[1])
    data = yaml.load(path.read_text(encoding="utf-8"), Loader=_LOADER)  # noqa: S506
    _YAML_CACHE[path] = (stamp, data)
    return copy.deepcopy(data)


def read_yaml(path: Path, model: type[M]) -> M:
    try:
        data = _parse_yaml(path)
    except FileNotFoundError as exc:
        raise ConfigError(f"missing config file: {path}") from exc
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path.name} is not valid YAML: {exc}") from exc
    try:
        return model.model_validate(data or {})
    except ValidationError as exc:
        raise ConfigError(f"{path.name} is invalid:\n{exc}") from exc


def _apply_env(settings: Settings, secrets: Secrets) -> Settings:
    data = settings.model_dump(by_alias=True)
    if secrets.user_agent:
        data["user_agent"] = secrets.user_agent
    if secrets.database_url:
        data["database_url"] = secrets.database_url.get_secret_value()
    if secrets.llm_provider:
        data["llm"]["provider"] = secrets.llm_provider
    if secrets.log_level:
        data["logging"]["level"] = secrets.log_level.upper()
    try:
        return Settings.model_validate(data)
    except ValidationError as exc:
        # Input values are omitted because overrides may carry credentials.
        fields = ", ".join(".".join(map(str, error["loc"])) for error in exc.errors())
        raise ConfigError(f"invalid environment override for: {fields}") from None


def _resolve_paths(settings: Settings, root: Path) -> None:
    url = settings.database_url
    if url.startswith(_SQLITE_PREFIX):
        location = url.removeprefix(_SQLITE_PREFIX)
        if location != ":memory:" and not Path(location).is_absolute():
            settings.database_url = f"{_SQLITE_PREFIX}{(root / location).as_posix()}"
    profile = settings.crawl.profile_dir
    if profile is not None and not profile.is_absolute():
        settings.crawl.profile_dir = root / profile
    dnc = settings.compliance.do_not_contact_file
    if dnc is not None and not dnc.is_absolute():
        settings.compliance.do_not_contact_file = root / dnc


def load_config(config_dir: Path | str | None = None) -> AppConfig:
    """Load every config file. Relative paths resolve against the project root.

    The directory is ``config_dir``, else ``$GTM_CONFIG_DIR``, else ``./config``.
    """
    directory = Path(config_dir or os.environ.get("GTM_CONFIG_DIR") or "config").resolve()
    root = directory.parent
    secrets = Secrets(_env_file=root / ".env", _env_file_encoding="utf-8")
    settings = _apply_env(read_yaml(directory / "settings.yaml", Settings), secrets)
    _resolve_paths(settings, root)
    return AppConfig(
        root=root,
        settings=settings,
        sources=read_yaml(directory / "sources.yaml", SourcesConfig),
        icp=read_yaml(directory / "icp.yaml", IcpConfig),
        rate_limits=read_yaml(directory / "rate_limits.yaml", RateLimitsConfig),
        fingerprints=read_yaml(directory / "fingerprints.yaml", FingerprintConfig),
        secrets=secrets,
    )
