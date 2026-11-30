"""Platform collection through Agent Reach. Read actions only.

Every call names its backend. Agent Reach can copy a login from the operator's own
Chrome when a site backend is used, so the three modes are kept apart:

- ``direct``: a tool or API that uses no browser and no login.
- ``public``: ``--backend public-web``, a third-party search index or page reader.
- ``site``: the shared browser. Allowed only with ``--allow-high-risk`` and a channel
  listed in ``agent_reach.burner_channels``.

Management commands (add, login, update, configure) are never run, and neither is
``check``, which can open the browser.

Left out on purpose: ``youtube transcribe`` spends a paid speech-to-text quota, and
``web read`` would fetch pages through a third party, around robots.txt and blocks.
"""

import asyncio
import json
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any
from urllib.parse import urlsplit

from spyne_gtm.collectors.agent_reach_client import (
    AgentReachClient,
    ReachError,
    ReachFailure,
    ReachItem,
    ReachReply,
    parse_object,
    parse_reply,
)
from spyne_gtm.core.base import BaseCollector, CollectionResult
from spyne_gtm.core.cache import ContentCache
from spyne_gtm.core.compliance import ComplianceGuard, platform_for_host
from spyne_gtm.core.config import AppConfig
from spyne_gtm.core.log import get_logger
from spyne_gtm.core.models import (
    CollectOutcome,
    RawDocument,
    Record,
    ScrapeJob,
    SourceType,
    content_hash,
)
from spyne_gtm.core.ratelimit import DomainRateLimiter, backoff_delay
from spyne_gtm.core.robots import RobotsGate

NAME = "agent_reach"
PUBLIC_BACKEND = "public-web"
SITE_BACKEND = "opencli"
SUPPORTED_VERSION = "1.6."
CACHE_NAMESPACE = "agent_reach"
COOLDOWN_NAMESPACE = "cooldown"
DEFAULT_COOLDOWN_SECONDS = 3600  # Agent Reach's own pause after a rate limit
DEFAULT_SUBTITLE_LANGUAGES = "en,en-orig"
MAX_TARGET_CHARS = 500
MAX_LIMIT = 50
_RETRYABLE = {"TIMEOUT", "UPSTREAM_BROKEN"}
_OUTCOMES = {
    "NEED_SETUP": CollectOutcome.UNAVAILABLE,
    "NEED_LOGIN": CollectOutcome.UNAVAILABLE,
    "BUSY": CollectOutcome.UNAVAILABLE,
    "UNSUPPORTED": CollectOutcome.UNAVAILABLE,
    "PLATFORM_BLOCKED": CollectOutcome.BLOCKED,
    "RATE_LIMITED": CollectOutcome.RATE_LIMITED,
}
_WAIT_HINT = re.compile(r"[Ww]ait (\d{1,6}) seconds")
_SINCE = re.compile(r"([1-9]\d{0,3})([hdw])")
_SINCE_UNITS = {"h": "hours", "d": "days", "w": "weeks"}
_LANGUAGES = re.compile(r"[A-Za-z-]{2,12}(,[A-Za-z-]{2,12}){0,5}")
_LINKEDIN_JOB = re.compile(r"/jobs/view/(?:[^/]+-)?\d+/?")
log = get_logger(__name__)


class Mode(StrEnum):
    DIRECT = "direct"
    PUBLIC = "public"
    SITE = "site"


@dataclass(frozen=True)
class ActionSpec:
    channel: str
    action: str
    mode: Mode
    backend: str
    reads_target: bool = False  # the target is one page, video or repository
    options: tuple[str, ...] = ("limit",)


def _search(channel: str, mode: Mode, backend: str, name: str = "search") -> ActionSpec:
    return ActionSpec(channel, name, mode, backend)


def _read(channel: str, mode: Mode, backend: str, name: str = "read") -> ActionSpec:
    return ActionSpec(channel, name, mode, backend, reads_target=True, options=())


def _listing(channel: str, name: str) -> ActionSpec:
    return ActionSpec(channel, name, Mode.SITE, SITE_BACKEND, reads_target=True)


_S = SourceType
ACTIONS: dict[SourceType, dict[str, ActionSpec]] = {
    source: {spec.action: spec for spec in specs}
    for source, specs in {
        _S.SEARCH: [_search("web", Mode.DIRECT, "exa")],
        _S.GITHUB: [
            _search("github", Mode.DIRECT, "github-api"),
            _read("github", Mode.DIRECT, "github-api"),
        ],
        _S.YOUTUBE: [
            _search("youtube", Mode.DIRECT, "yt-dlp"),
            _read("youtube", Mode.DIRECT, "yt-dlp"),
            ActionSpec("youtube", "subtitle", Mode.DIRECT, "yt-dlp", True, ("lang",)),
        ],
        _S.REDDIT: [
            _search("reddit", Mode.PUBLIC, PUBLIC_BACKEND),
            _read("reddit", Mode.PUBLIC, PUBLIC_BACKEND),
            _listing("reddit", "subreddit"),
        ],
        _S.LINKEDIN: [
            ActionSpec(
                "linkedin", "jobs", Mode.PUBLIC, PUBLIC_BACKEND, options=("location", "limit")
            ),
            _read("linkedin", Mode.PUBLIC, PUBLIC_BACKEND),
        ],
        _S.FACEBOOK: [
            _search("facebook", Mode.PUBLIC, PUBLIC_BACKEND),
            _read("facebook", Mode.SITE, SITE_BACKEND, "profile"),
        ],
        _S.TWITTER: [
            _search("twitter", Mode.PUBLIC, PUBLIC_BACKEND),
            _read("twitter", Mode.SITE, SITE_BACKEND, "profile"),
            _listing("twitter", "tweets"),
            _read("twitter", Mode.SITE, SITE_BACKEND, "thread"),
        ],
        _S.INSTAGRAM: [
            _search("instagram", Mode.SITE, SITE_BACKEND),
            _read("instagram", Mode.SITE, SITE_BACKEND, "profile"),
            _listing("instagram", "posts"),
        ],
    }.items()
}


class Capability(Record):
    """Whether one action can run now, and if not, why."""

    source: SourceType
    action: str
    mode: Mode
    available: bool
    reason: str = ""
    setup_status: str = ""  # from ``agent-reach doctor``
    experimental: bool = False


@dataclass(frozen=True)
class _Installed:
    version: str
    declared: dict[tuple[str, str], tuple[frozenset[str], bool]]  # backends, has public route
    status: dict[str, str]


class _Rejected(Exception):
    def __init__(self, reason: str, outcome: CollectOutcome = CollectOutcome.ERROR) -> None:
        super().__init__(reason)
        self.reason = reason
        self.outcome = outcome


class AgentReachCollector(BaseCollector):
    name = NAME

    def __init__(
        self,
        config: AppConfig,
        guard: ComplianceGuard,
        limiter: DomainRateLimiter,
        robots: RobotsGate,
        cache: ContentCache,
        client: AgentReachClient | None = None,
        *,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._config = config
        self._guard = guard
        self._limiter = limiter
        self._robots = robots
        self._cache = cache
        self._client = client or AgentReachClient()
        self._clock = clock
        self._sleep = sleep
        self._installed: _Installed | None = None
        self._load_lock = asyncio.Lock()
        #: Actions found to be missing their setup during this run.
        self._disabled: dict[tuple[SourceType, str, Mode], str] = {}

    @property
    def _timeout(self) -> float:
        return self._config.settings.agent_reach.timeout_seconds

    # -- capability map --------------------------------------------------

    async def _load(self) -> _Installed:
        """Ask the installed Agent Reach what it offers. Both commands are offline."""
        async with self._load_lock:
            if self._installed is None:
                channels = parse_object(await self._client.run(["channels"], timeout=self._timeout))
                doctor = parse_object(await self._client.run(["doctor"], timeout=self._timeout))
                try:
                    declared = {
                        (channel["name"], action["name"]): (
                            frozenset(action["backends"]),
                            bool(action["public_web"]),
                        )
                        for channel in channels["channels"]
                        for action in channel["actions"]
                    }
                    version = str(doctor["result"]["version"])
                    status = {
                        row["channel"]: str(row["status"]) for row in doctor["result"]["channels"]
                    }
                except (KeyError, TypeError):
                    raise ReachFailure(
                        "UNSUPPORTED", "unexpected reply from agent-reach channels or doctor"
                    ) from None
                if not version.startswith(SUPPORTED_VERSION):
                    log.warning("untested_agent_reach_version", version=version)
                self._installed = _Installed(version, declared, status)
            return self._installed

    def _assess(self, source: SourceType, spec: ActionSpec, installed: _Installed) -> str:
        """Why the action cannot run, or an empty string."""
        decision = self._guard.check(source, "availability check")
        if not decision.allowed:
            return decision.reason
        declared = installed.declared.get((spec.channel, spec.action))
        if declared is None:
            return "the installed Agent Reach does not offer this action"
        backends, has_public_route = declared
        if spec.mode is Mode.PUBLIC:
            if not has_public_route:
                return "the installed Agent Reach has no public route for this action"
        elif spec.backend not in backends:
            return f"the installed Agent Reach has no {spec.backend} backend for this action"
        if spec.mode is Mode.SITE:
            if source not in self._config.settings.agent_reach.burner_channels:
                return (
                    "needs a login: set up a burner account in an isolated browser profile, "
                    f"then add {source} to agent_reach.burner_channels"
                )
            if not self._guard.allow_high_risk:
                return "using a logged-in browser needs --allow-high-risk"
            if installed.status.get(spec.channel, "not_added") == "not_added":
                return "the channel is not added in Agent Reach"
        return self._disabled.get((source, spec.action, spec.mode), "")

    async def capabilities(self) -> list[Capability]:
        """Every known action with its availability."""
        try:
            installed: _Installed | None = await self._load()
            failure = ""
        except ReachFailure as exc:
            installed, failure = None, exc.message
        found: list[Capability] = []
        for source, specs in ACTIONS.items():
            for spec in specs.values():
                reason = failure if installed is None else self._assess(source, spec, installed)
                found.append(
                    Capability(
                        source=source,
                        action=spec.action,
                        mode=spec.mode,
                        available=not reason,
                        reason=reason,
                        setup_status=installed.status.get(spec.channel, "") if installed else "",
                        experimental=self._config.sources.sources[source].experimental,
                    )
                )
        return found

    async def is_healthy(self) -> bool:
        try:
            await self._load()
        except ReachFailure as exc:
            log.warning("agent_reach_unavailable", code=exc.code, reason=exc.message)
            return False
        return True

    # -- collection ------------------------------------------------------

    def supports(self, job: ScrapeJob) -> bool:
        return job.source_type in ACTIONS

    async def collect(self, job: ScrapeJob) -> CollectionResult:
        """Run one read action.

        Params: ``action`` (default: ``read`` for a URL, else the search), ``limit``,
        ``location`` (LinkedIn jobs), ``lang`` (subtitles), ``since`` ("24h", "7d",
        "2w"), ``site`` (use the logged-in browser), ``use_cache``.
        """
        try:
            return await self._collect(job)
        except _Rejected as exc:
            return CollectionResult(outcome=exc.outcome, reason=exc.reason)
        except ReachFailure as exc:
            return CollectionResult(
                outcome=_OUTCOMES.get(exc.code, CollectOutcome.ERROR),
                reason=f"{exc.code}: {exc.message}",
            )

    async def _collect(self, job: ScrapeJob) -> CollectionResult:
        source = job.source_type
        spec = self._spec(job)
        target = self._target(job, spec)
        cutoff = self._cutoff(job.params.get("since"))
        decision = self._guard.check(source, target)
        if not decision.allowed:
            raise _Rejected(decision.reason, CollectOutcome.SKIPPED)
        installed = await self._load()
        if reason := self._assess(source, spec, installed):
            raise _Rejected(reason, CollectOutcome.UNAVAILABLE)
        args = self._arguments(job, spec, target)
        if spec.mode is Mode.PUBLIC and spec.reads_target:
            await self._check_robots(source, target)

        key = content_hash(json.dumps([installed.version, *args]))
        use_cache = bool(job.params.get("use_cache", True))
        if use_cache and (hit := await self._cache.get(key)):
            return self._documents(job, spec, ReachReply.model_validate_json(hit.value), cutoff)
        # All Exa and Jina traffic shares Agent Reach's "web" channel and its pause.
        limit_key = "web" if spec.mode is Mode.PUBLIC else spec.channel
        if waiting := await self._cooling(limit_key):
            return CollectionResult(
                outcome=CollectOutcome.RATE_LIMITED,
                reason=f"{limit_key} is paused after a rate limit",
                retry_after_seconds=waiting,
            )

        reply = await self._call(source, args)
        if reply.error is not None:
            return await self._failed(source, spec, limit_key, reply, reply.error)
        if use_cache:
            # Personal profiles are never stored, not even in the cache.
            kept = [i for i in reply.items if not self._guard.is_personal_profile(i.url or "")]
            reply = reply.model_copy(update={"items": kept})
            await self._cache.set(
                key,
                reply.model_dump_json(),
                namespace=CACHE_NAMESPACE,
                ttl_seconds=self._config.settings.cache.url_ttl_seconds,
            )
        return self._documents(job, spec, reply, cutoff)

    # -- input ------------------------------------------------------------

    def _spec(self, job: ScrapeJob) -> ActionSpec:
        specs = ACTIONS.get(job.source_type)
        if specs is None:
            raise _Rejected(f"Agent Reach has no actions for {job.source_type}")
        name = job.params.get("action")
        if name is None:
            if _is_url(job.target):
                name = "read"
            else:
                name = "jobs" if job.source_type is SourceType.LINKEDIN else "search"
        spec = specs.get(str(name))
        if spec is None:
            raise _Rejected(
                f"no '{name}' action for {job.source_type}; available: {', '.join(specs)}",
                CollectOutcome.UNAVAILABLE,
            )
        if job.params.get("site"):
            if spec.channel in ("web", "github", "youtube"):
                raise _Rejected(f"{job.source_type} has no logged-in route")
            return ActionSpec(
                spec.channel,
                spec.action,
                Mode.SITE,
                SITE_BACKEND,
                spec.reads_target,
                spec.options,
            )
        return spec

    def _target(self, job: ScrapeJob, spec: ActionSpec) -> str:
        target = job.target.strip()
        _check_argument("target", target)
        if spec.reads_target and _is_url(target):
            try:
                parts = urlsplit(target)
                platform = platform_for_host((parts.hostname or "").lower())
            except ValueError:
                raise _Rejected("target is not a valid URL") from None
            if platform is not job.source_type:
                raise _Rejected(f"not a {job.source_type} URL", CollectOutcome.SKIPPED)
            if job.source_type is SourceType.LINKEDIN and not _LINKEDIN_JOB.fullmatch(parts.path):
                raise _Rejected(
                    "Agent Reach reads LinkedIn job pages only, not company or people pages",
                    CollectOutcome.UNAVAILABLE,
                )
        elif spec.mode is Mode.PUBLIC and spec.reads_target:
            raise _Rejected("a public read needs a full URL")
        return target

    def _arguments(self, job: ScrapeJob, spec: ActionSpec, target: str) -> list[str]:
        args = [spec.channel, spec.action]
        if "limit" in spec.options:
            limit = job.params.get("limit", 5)
            if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
                raise _Rejected("limit must be a positive whole number")
            args.append(f"--limit={min(limit, MAX_LIMIT)}")
        if "location" in spec.options and (location := job.params.get("location")):
            location = str(location).strip()
            _check_argument("location", location)
            args.append(f"--location={location}")
        if "lang" in spec.options:
            languages = str(job.params.get("lang", DEFAULT_SUBTITLE_LANGUAGES))
            if not _LANGUAGES.fullmatch(languages):
                raise _Rejected("lang must be language codes separated by commas")
            args.append(f"--lang={languages}")
        args += [f"--backend={spec.backend}", f"--timeout={self._timeout:g}", target]
        return args

    def _cutoff(self, since: Any) -> datetime | None:
        if since is None:
            return None
        match = _SINCE.fullmatch(str(since).strip())
        if match is None:
            raise _Rejected("since must look like 24h, 7d or 2w")
        span = timedelta(**{_SINCE_UNITS[match[2]]: int(match[1])})
        return datetime.fromtimestamp(self._clock(), UTC) - span

    async def _check_robots(self, source: SourceType, url: str) -> None:
        if not self._config.sources.sources[source].respect_robots:
            return
        decision = await self._robots.check(url)
        if not decision.allowed:
            outcome = CollectOutcome.UNAVAILABLE if decision.deferred else CollectOutcome.SKIPPED
            raise _Rejected(decision.reason, outcome)

    # -- calling -----------------------------------------------------------

    async def _call(self, source: SourceType, args: list[str]) -> ReachReply:
        """Run the action, retrying only timeouts and broken upstreams."""
        policy = self._config.rate_limits.policy_for(source.value, source)
        attempt = 0
        while True:
            try:
                reply = parse_reply(await self._client.run(args, timeout=self._timeout))
                code = reply.error.code if reply.error else None
                # A page without usable public content will not improve on retry.
                empty = any(a.get("result") == "INSUFFICIENT_CONTENT" for a in reply.meta.attempts)
                retry = code in _RETRYABLE and not empty
                if not retry or attempt >= policy.max_retries:
                    return reply
            except ReachFailure as exc:
                if exc.code not in _RETRYABLE or attempt >= policy.max_retries:
                    raise
                code = exc.code
            attempt += 1
            delay = backoff_delay(policy, attempt)
            log.info("agent_reach_retry", source=source.value, code=code, attempt=attempt)
            await self._sleep(delay)
            await self._limiter.acquire(source.value, source)

    async def _failed(
        self,
        source: SourceType,
        spec: ActionSpec,
        limit_key: str,
        reply: ReachReply,
        error: ReachError,
    ) -> CollectionResult:
        outcome = _OUTCOMES.get(error.code, CollectOutcome.ERROR)
        if any(a.get("result") == "INSUFFICIENT_CONTENT" for a in reply.meta.attempts):
            outcome = CollectOutcome.INCOMPLETE
        retry_after: float | None = None
        if outcome is CollectOutcome.RATE_LIMITED:
            match = _WAIT_HINT.search(error.hint)
            retry_after = float(match[1]) if match else float(DEFAULT_COOLDOWN_SECONDS)
            await self._start_cooldown(limit_key, retry_after)
        if error.code == "NEED_SETUP":
            self._disabled[(source, spec.action, spec.mode)] = f"NEED_SETUP: {error.message}"
        return CollectionResult(
            outcome=outcome,
            reason=f"{error.code}: {error.message}"[:300],
            retry_after_seconds=retry_after,
        )

    # -- rate-limit pauses, kept in the database -----------------------------

    async def _start_cooldown(self, key: str, seconds: float) -> None:
        log.warning("rate_limit_pause", channel=key, seconds=round(seconds))
        await self._cache.set(
            content_hash(f"{COOLDOWN_NAMESPACE}:{key}"),
            json.dumps({"until": self._clock() + seconds}),
            namespace=COOLDOWN_NAMESPACE,
            ttl_seconds=int(seconds) + 1,
        )

    async def _cooling(self, key: str) -> float | None:
        hit = await self._cache.get(content_hash(f"{COOLDOWN_NAMESPACE}:{key}"))
        if hit is None:
            return None
        remaining = float(json.loads(hit.value)["until"]) - self._clock()
        return remaining if remaining > 0 else None

    # -- output -------------------------------------------------------------

    def _documents(
        self, job: ScrapeJob, spec: ActionSpec, reply: ReachReply, cutoff: datetime | None
    ) -> CollectionResult:
        documents: dict[str, RawDocument] = {}
        refused = old = 0
        confidence = _confidence(spec)
        for item in reply.items:
            url = (item.url or "").strip()
            if not url and spec.reads_target and _is_url(job.target):
                url = job.target.strip()
            # Search results can point anywhere, including places we must not collect.
            if not self._may_keep(job.source_type, url):
                refused += 1
                continue
            published = _published(item)
            if cutoff is not None and published is not None and published < cutoff:
                old += 1
                continue
            content = item.text or item.title or ""
            documents.setdefault(
                url,
                RawDocument(
                    url=url,
                    source=job.source_type,
                    title=item.title,
                    published_at=published,
                    content_markdown=content,
                    html_hash=content_hash(content),
                    collector_used=f"{NAME}:{reply.backend or spec.backend}",
                    confidence=confidence,
                    job_id=job.id,
                ),
            )
        notes = []
        if not reply.items:
            notes.append("no items returned")
        if refused:
            notes.append(f"{refused} dropped by compliance rules")
        if old:
            notes.append(f"{old} older than the requested period")
        return CollectionResult(
            outcome=CollectOutcome.OK,
            reason="; ".join(notes),
            documents=list(documents.values()),
        )

    def _may_keep(self, source: SourceType, url: str) -> bool:
        if not _is_url(url) or self._guard.is_personal_profile(url):
            return False
        return self._guard.check(source, url).allowed


def _is_url(value: str) -> bool:
    return value.strip().lower().startswith(("http://", "https://"))


def _check_argument(name: str, value: str) -> None:
    """Refuse text that Agent Reach could read as an option or that has no meaning."""
    if not value or len(value) > MAX_TARGET_CHARS:
        raise _Rejected(f"{name} must be 1 to {MAX_TARGET_CHARS} characters")
    if value.startswith("-"):
        raise _Rejected(f"{name} must not start with '-'")
    if not value.isprintable():
        raise _Rejected(f"{name} must not contain control characters")


def _published(item: ReachItem) -> datetime | None:
    if not item.published_at:
        return None
    try:
        moment = datetime.fromisoformat(item.published_at.strip())
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _confidence(spec: ActionSpec) -> float:
    """How far the content can be trusted to be what the platform shows."""
    if spec.mode is Mode.PUBLIC:
        return 0.7 if spec.reads_target else 0.5
    if spec.mode is Mode.SITE:
        return 0.8
    return 0.6 if spec.channel == "web" else 0.9
