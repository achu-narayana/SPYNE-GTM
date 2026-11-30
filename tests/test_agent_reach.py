"""The Agent Reach wrapper, against recorded replies and a stand-in command.

Files in ``fixtures/agent_reach`` were recorded from Agent Reach 1.6.1 with names and
text replaced. Replies built in this module are synthetic.
"""

import asyncio
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from spyne_gtm.collectors import agent_reach_client
from spyne_gtm.collectors.agent_reach_client import (
    AgentReachClient,
    ReachFailure,
    child_environment,
    parse_reply,
)
from spyne_gtm.collectors.agent_reach_collector import ACTIONS, AgentReachCollector, Mode
from spyne_gtm.core.cache import ContentCache
from spyne_gtm.core.compliance import ComplianceGuard
from spyne_gtm.core.config import AppConfig
from spyne_gtm.core.models import CollectOutcome, ScrapeJob, SourceType
from spyne_gtm.core.netguard import NetworkPolicy
from spyne_gtm.core.ratelimit import CircuitBreaker, DomainRateLimiter
from spyne_gtm.core.robots import RobotsGate, RobotsResponse
from spyne_gtm.core.router import Router
from spyne_gtm.core.storage import CacheRow, Database

RECORDED = Path(__file__).parent / "fixtures" / "agent_reach"
NOW = 1_796_000_000.0  # 2026-11-30
S = SourceType
OK = CollectOutcome.OK
UNAVAILABLE = CollectOutcome.UNAVAILABLE
SKIPPED = CollectOutcome.SKIPPED
LIMITED = CollectOutcome.RATE_LIMITED
ERROR = CollectOutcome.ERROR
JOB_URL = "https://www.linkedin.com/jobs/view/4000000001"
POST_URL = "https://www.reddit.com/r/askcarsales/comments/abc/title/"


def recorded(name: str) -> str:
    return (RECORDED / f"{name}.json").read_text(encoding="utf-8")


def reply(
    items: Sequence[dict[str, Any]] = (),
    *,
    code: str | None = None,
    hint: str = "",
    attempts: Sequence[dict[str, Any]] = (),
    backend: str = "public-web",
) -> str:
    return json.dumps(
        {
            "schema_version": 1,
            "ok": code is None,
            "backend": None if code else backend,
            "items": list(items),
            "meta": {"attempts": list(attempts)},
            "error": {"code": code, "message": "synthetic", "hint": hint} if code else None,
        }
    )


def item(url: str | None, published: str | None = None) -> dict[str, Any]:
    return {"title": "t", "url": url, "author": "someone", "published_at": published, "text": "x"}


class Scripted(AgentReachClient):
    """Answers channels and doctor from recordings, actions from a script."""

    def __init__(self, *replies: str | ReachFailure, doctor: str | None = None) -> None:
        super().__init__()
        self.replies = list(replies) or [reply()]
        self.doctor = doctor or recorded("doctor")
        self.calls: list[list[str]] = []

    async def run(self, args: Sequence[str], *, timeout: float) -> str:  # noqa: ASYNC109
        if args[0] == "channels":
            return recorded("channels")
        if args[0] == "doctor":
            return self.doctor
        self.calls.append(list(args))
        next_reply = self.replies[min(len(self.calls), len(self.replies)) - 1]
        if isinstance(next_reply, ReachFailure):
            raise next_reply
        return next_reply


class Harness:
    def __init__(self, config: AppConfig, database: Database) -> None:
        self.config = config
        self.database = database
        self.now = NOW
        self.slept: list[float] = []
        self.robots_text = ""
        self.robots_urls: list[str] = []

    async def _robots(self, url: str, _agent: str) -> RobotsResponse:
        self.robots_urls.append(url)
        return RobotsResponse(200, self.robots_text)

    async def _sleep(self, seconds: float) -> None:
        self.slept.append(seconds)

    def collector(
        self, client: AgentReachClient, *, allow_high_risk: bool = True
    ) -> AgentReachCollector:
        async def public(_host: str) -> list[str]:
            return ["93.184.216.34"]

        return AgentReachCollector(
            self.config,
            ComplianceGuard(
                self.config.settings.compliance,
                self.config.sources,
                allow_high_risk=allow_high_risk,
            ),
            DomainRateLimiter(self.config.rate_limits),
            RobotsGate("bot", NetworkPolicy(public), fetcher=self._robots),
            ContentCache(self.database, clock=lambda: self.now),
            client,
            clock=lambda: self.now,
            sleep=self._sleep,
        )


@pytest.fixture
def harness(fast_config: AppConfig, database: Database) -> Harness:
    for policy in fast_config.rate_limits.sources.values():
        policy.requests_per_minute = 6000
        policy.burst = 50
    return Harness(fast_config, database)


def job(source: SourceType, target: str, **params: Any) -> ScrapeJob:
    return ScrapeJob(source_type=source, target=target, params=params)


# -- contract with the installed version -------------------------------------


def test_action_table_matches_the_recorded_capabilities() -> None:
    channels = {
        (channel["name"], action["name"]): action
        for channel in json.loads(recorded("channels"))["channels"]
        for action in channel["actions"]
    }
    for source, specs in ACTIONS.items():
        for spec in specs.values():
            declared = channels[(spec.channel, spec.action)]
            if spec.mode is Mode.PUBLIC:
                assert declared["public_web"], (source, spec.action)
            else:
                assert spec.backend in declared["backends"], (source, spec.action)
            # Browser backends are only ever used in site mode.
            assert (spec.backend == "opencli") == (spec.mode is Mode.SITE)
            params = {p["name"] for p in declared["params"]}
            assert set(spec.options) <= params, (source, spec.action)


@pytest.mark.parametrize(
    ("name", "ok", "code", "items"),
    [
        ("web_search", True, None, 3),
        ("github_search", True, None, 3),
        ("youtube_search", True, None, 3),
        ("reddit_search", False, "RATE_LIMITED", 0),
        ("linkedin_jobs", False, "RATE_LIMITED", 0),
        ("bad_input", False, "BAD_INPUT", 0),
    ],
)
def test_recorded_replies_parse(name: str, ok: bool, code: str | None, items: int) -> None:
    parsed = parse_reply(recorded(name))
    assert (parsed.ok, parsed.error.code if parsed.error else None) == (ok, code)
    assert len(parsed.items) == items
    assert not hasattr(parsed.items[0] if parsed.items else parsed, "author")


@pytest.mark.parametrize(
    ("output", "code"),
    [
        ("", "UPSTREAM_BROKEN"),
        ("Traceback (most recent call last):", "UPSTREAM_BROKEN"),
        ('{"schema_version": 2, "ok": true}', "UNSUPPORTED"),
        ("[1]", "UNSUPPORTED"),
        ('{"schema_version": 1}', "UNSUPPORTED"),
        ('{"schema_version": 1, "ok": false}', "UNSUPPORTED"),
    ],
)
def test_bad_output_is_reported(output: str, code: str) -> None:
    with pytest.raises(ReachFailure) as caught:
        parse_reply(output)
    assert caught.value.code == code


def test_log_lines_before_the_reply_are_tolerated() -> None:
    assert parse_reply("downloading...\n" + reply()).ok


# -- the subprocess ------------------------------------------------------------


def stand_in(tmp_path: Path, body: str) -> AgentReachClient:
    script = tmp_path / "reach.py"
    script.write_text("import json, os, sys, time\n" + body, encoding="utf-8")
    return AgentReachClient([sys.executable, str(script)])


async def test_arguments_arrive_unchanged_and_secrets_do_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("ANTHROPIC_API_KEY", "GITHUB_TOKEN", "GH_TOKEN", "GTM_PROXY_URL"):
        monkeypatch.setenv(name, "secret")
    client = stand_in(
        tmp_path,
        "print(json.dumps({'args': sys.argv[1:], 'env': sorted(os.environ),"
        " 'text': 'caf\\u00e9 \\u4e2d'}, ensure_ascii=False)); sys.exit(1)",
    )
    args = ["web", "search", 'a & b | c > d "quoted" %PATH% $(x) ; rm']
    seen = json.loads(await client.run(args, timeout=30))
    assert seen["args"] == args
    assert seen["text"] == "café 中"
    names = {name.upper() for name in seen["env"]}
    assert "PYTHONUTF8" in names
    assert not names & {"ANTHROPIC_API_KEY", "GITHUB_TOKEN", "GH_TOKEN", "GTM_PROXY_URL"}


def test_environment_filter_ignores_case() -> None:
    assert child_environment({"gtm_x": "1", "Gh_Token": "2", "PATH": "p"}) == {
        "PATH": "p",
        "PYTHONUTF8": "1",
    }


async def test_a_hung_command_is_killed_with_its_children(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(agent_reach_client, "KILL_GRACE_SECONDS", 0.0)
    marker = tmp_path / "alive.txt"
    child = f"import time; time.sleep(4); open({str(marker)!r}, 'w').write('x')"
    client = stand_in(
        tmp_path,
        f"import subprocess; subprocess.Popen([sys.executable, '-c', {child!r}]); time.sleep(60)",
    )
    with pytest.raises(ReachFailure) as caught:
        await client.run([], timeout=1.5)
    assert caught.value.code == "TIMEOUT"
    await asyncio.sleep(5)
    assert not marker.exists()


async def test_missing_command_and_batch_files_are_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ReachFailure, match="not installed"):
        await AgentReachClient(["no-such-agent-reach"]).run([], timeout=1)
    monkeypatch.setattr("shutil.which", lambda _name: str(tmp_path / "agent-reach.CMD"))
    with pytest.raises(ReachFailure, match="batch file"):
        await AgentReachClient().run([], timeout=1)


# -- commands ----------------------------------------------------------------

CASES = [
    (S.SEARCH, "car dealer", {}, ["web", "search", "--limit=5", "--backend=exa"]),
    (S.GITHUB, "dms", {}, ["github", "search", "--limit=5", "--backend=github-api"]),
    (S.GITHUB, "org/repo", {"action": "read"}, ["github", "read", "--backend=github-api"]),
    (S.GITHUB, "https://github.com/o/r", {}, ["github", "read", "--backend=github-api"]),
    (
        S.YOUTUBE,
        "walkaround",
        {"limit": 500},
        ["youtube", "search", "--limit=50", "--backend=yt-dlp"],
    ),
    (
        S.YOUTUBE,
        "abcdefghijk",
        {"action": "subtitle"},
        ["youtube", "subtitle", "--lang=en,en-orig", "--backend=yt-dlp"],
    ),
    (S.REDDIT, "photos", {}, ["reddit", "search", "--limit=5", "--backend=public-web"]),
    (S.REDDIT, POST_URL, {}, ["reddit", "read", "--backend=public-web"]),
    (
        S.LINKEDIN,
        "photographer",
        {"location": "Austin, TX"},
        ["linkedin", "jobs", "--limit=5", "--location=Austin, TX", "--backend=public-web"],
    ),
    (S.LINKEDIN, JOB_URL, {}, ["linkedin", "read", "--backend=public-web"]),
    (S.FACEBOOK, "dealer", {}, ["facebook", "search", "--limit=5", "--backend=public-web"]),
]


@pytest.mark.parametrize(("source", "target", "params", "expected"), CASES)
async def test_every_command_names_its_backend(
    harness: Harness,
    source: SourceType,
    target: str,
    params: dict[str, Any],
    expected: list[str],
) -> None:
    client = Scripted()
    result = await harness.collector(client).collect(job(source, target, **params))
    assert result.outcome is OK, result.reason
    assert client.calls == [[*expected, "--timeout=60", target]]


@pytest.mark.parametrize(
    ("source", "target", "params"),
    [
        (S.SEARCH, "--backend=opencli", {}),
        (S.SEARCH, "a\nb", {}),
        (S.SEARCH, "x" * 501, {}),
        (S.LINKEDIN, "photographer", {"location": "-h"}),
        (S.YOUTUBE, "abcdefghijk", {"action": "subtitle", "lang": "en --exec=x"}),
        (S.SEARCH, "dealer", {"limit": 0}),
        (S.SEARCH, "dealer", {"limit": "5"}),
        (S.SEARCH, "dealer", {"since": "yesterday"}),
        (S.SEARCH, "dealer", {"action": "login"}),
        (S.GITHUB, "https://gitlab.example/o/r", {}),
        (S.REDDIT, "abc123", {"action": "read"}),
        (S.REDDIT, "https://www.linkedin.com/jobs/view/1", {}),
        (S.LINKEDIN, "https://www.linkedin.com/company/acme", {}),
        (S.LINKEDIN, "https://www.linkedin.com/in/someone", {}),
        (S.YOUTUBE, "abcdefghijk", {"action": "transcribe"}),
        (S.SEARCH, "https://example.com", {"action": "read"}),
        (S.GITHUB, "dms", {"site": True}),
    ],
)
async def test_bad_or_forbidden_requests_run_nothing(
    harness: Harness, source: SourceType, target: str, params: dict[str, Any]
) -> None:
    client = Scripted()
    result = await harness.collector(client).collect(job(source, target, **params))
    assert result.outcome is not OK
    assert result.reason
    assert client.calls == []


# -- the logged-in browser ----------------------------------------------------

SITE_JOBS = [
    (S.REDDIT, "cars", {"action": "subreddit"}),
    (S.REDDIT, "photos", {"site": True}),
    (S.LINKEDIN, "photographer", {"site": True}),
    (S.FACEBOOK, "somepage", {"action": "profile"}),
]


def added(*channels: str) -> str:
    doctor = json.loads(recorded("doctor"))
    for row in doctor["result"]["channels"]:
        if row["channel"] in channels:
            row["status"] = "ready"
    return json.dumps(doctor)


@pytest.mark.parametrize(("source", "target", "params"), SITE_JOBS)
@pytest.mark.parametrize(
    ("burner", "allow", "channel_added", "reason"),
    [
        (False, True, True, "burner account"),
        (True, False, True, "--allow-high-risk"),
        (True, True, False, "not added"),
    ],
)
async def test_browser_use_needs_every_condition(
    harness: Harness,
    source: SourceType,
    target: str,
    params: dict[str, Any],
    burner: bool,
    allow: bool,
    channel_added: bool,
    reason: str,
) -> None:
    if burner:
        harness.config.settings.agent_reach.burner_channels = [source]
    client = Scripted(doctor=added(source.value) if channel_added else None)
    subject = harness.collector(client, allow_high_risk=allow)
    result = await subject.collect(job(source, target, **params))
    assert result.outcome in (UNAVAILABLE, SKIPPED)
    if allow or source is S.REDDIT:  # otherwise compliance refuses high-risk first
        assert reason in result.reason
    assert client.calls == []


@pytest.mark.parametrize(("source", "target", "params"), SITE_JOBS)
async def test_browser_use_when_every_condition_holds(
    harness: Harness, source: SourceType, target: str, params: dict[str, Any]
) -> None:
    harness.config.settings.agent_reach.burner_channels = [source]
    client = Scripted(doctor=added(source.value))
    result = await harness.collector(client).collect(job(source, target, **params))
    assert result.outcome is OK, result.reason
    assert "--backend=opencli" in client.calls[0]


async def test_high_risk_sources_need_the_flag(harness: Harness) -> None:
    client = Scripted()
    subject = harness.collector(client, allow_high_risk=False)
    result = await subject.collect(job(S.LINKEDIN, "photographer"))
    assert result.outcome is SKIPPED
    assert client.calls == []


async def test_capability_map(harness: Harness) -> None:
    found = await harness.collector(Scripted(), allow_high_risk=False).capabilities()
    table = {(c.source, c.action): c for c in found}
    assert table[(S.SEARCH, "search")].available
    assert table[(S.REDDIT, "search")].available
    assert "burner" in table[(S.REDDIT, "subreddit")].reason
    assert "high ToS risk" in table[(S.LINKEDIN, "jobs")].reason
    assert "disabled" in table[(S.TWITTER, "search")].reason
    assert table[(S.TWITTER, "search")].experimental
    assert table[(S.REDDIT, "search")].setup_status == "not_added"


async def test_removed_public_route_disables_the_action(harness: Harness) -> None:
    class Changed(Scripted):
        async def run(self, args: Sequence[str], *, timeout: float) -> str:  # noqa: ASYNC109
            output = await super().run(args, timeout=timeout)
            if args[0] != "channels":
                return output
            data = json.loads(output)
            for channel in data["channels"]:
                for action in channel["actions"]:
                    action["public_web"] = []
                    if channel["name"] == "web":
                        action["backends"] = ["opencli"]
            return json.dumps(data)

    client = Changed()
    subject = harness.collector(client)
    for source in (S.REDDIT, S.SEARCH):
        result = await subject.collect(job(source, "photos"))
        assert result.outcome is UNAVAILABLE, result.reason
    assert client.calls == []


async def test_not_installed_is_unavailable(harness: Harness) -> None:
    subject = harness.collector(AgentReachClient(["no-such-agent-reach"]))
    assert not await subject.is_healthy()
    result = await subject.collect(job(S.SEARCH, "dealer"))
    assert result.outcome is UNAVAILABLE
    assert "not installed" in result.reason
    assert not any(c.available for c in await subject.capabilities())


# -- results -------------------------------------------------------------------


async def test_recorded_search_becomes_documents(harness: Harness) -> None:
    result = await harness.collector(Scripted(recorded("github_search"))).collect(
        job(S.GITHUB, "dealer")
    )
    assert result.outcome is OK
    assert len(result.documents) == 3
    first = result.documents[0]
    assert first.collector_used == "agent_reach:github-api"
    assert first.title == "Recorded title 1"
    assert first.published_at is not None
    assert first.confidence == 0.9
    assert "example-author" not in first.model_dump_json()


async def test_undated_items_survive_the_period_filter(harness: Harness) -> None:
    items = [
        item("https://a.example.com/new", "2026-11-28T10:00:00.000Z"),
        item("https://a.example.com/old", "2026-01-01"),
        item("https://a.example.com/undated"),
        item("https://a.example.com/garbled", "last week"),
    ]
    result = await harness.collector(Scripted(reply(items))).collect(
        job(S.SEARCH, "dealer", since="7d")
    )
    assert [d.url.rsplit("/", 1)[1] for d in result.documents] == ["new", "undated", "garbled"]
    assert [d.date_unknown for d in result.documents] == [False, True, True]
    assert "1 older" in result.reason


async def test_results_pointing_at_forbidden_places_are_dropped(harness: Harness) -> None:
    harness.config.settings.compliance.domain_blocklist = ["blocked.example.com"]
    items = [
        item("https://ok.example.com/a"),
        item("https://blocked.example.com/a"),
        item("https://www.linkedin.com/in/a-person"),
        item("https://www.facebook.com/page"),
        item("http://127.0.0.1/"),
        item("javascript:alert(1)"),
        item(None),
    ]
    subject = harness.collector(Scripted(reply(items)), allow_high_risk=False)
    result = await subject.collect(job(S.SEARCH, "dealer", use_cache=False))
    assert [d.url for d in result.documents] == ["https://ok.example.com/a"]
    assert "6 dropped" in result.reason


async def test_personal_profiles_are_not_cached(harness: Harness) -> None:
    items = [item("https://ok.example.com/a"), item("https://www.linkedin.com/in/a-person")]
    subject = harness.collector(Scripted(reply(items)))
    await subject.collect(job(S.SEARCH, "dealer"))
    async with harness.database.read() as session:
        stored = [row.value for row in await session.scalars(select(CacheRow))]
    assert stored
    assert not any("a-person" in value for value in stored)


async def test_results_are_cached(harness: Harness) -> None:
    client = Scripted(reply([item("https://ok.example.com/a")]))
    subject = harness.collector(client)
    for _ in range(2):
        assert (await subject.collect(job(S.SEARCH, "dealer"))).documents
    assert len(client.calls) == 1
    await subject.collect(job(S.SEARCH, "dealer", use_cache=False))
    assert len(client.calls) == 2


# -- failures ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "outcome"),
    [
        ("NEED_LOGIN", UNAVAILABLE),
        ("PLATFORM_BLOCKED", CollectOutcome.BLOCKED),
        ("NOT_FOUND", ERROR),
        ("BAD_INPUT", ERROR),
        ("BUSY", UNAVAILABLE),
        ("SOMETHING_NEW", ERROR),
    ],
)
async def test_final_errors_run_once(harness: Harness, code: str, outcome: CollectOutcome) -> None:
    client = Scripted(reply(code=code))
    result = await harness.collector(client).collect(job(S.SEARCH, "dealer"))
    assert result.outcome is outcome
    assert len(client.calls) == 1


@pytest.mark.parametrize(
    "failure",
    [
        reply(code="TIMEOUT"),
        reply(code="UPSTREAM_BROKEN"),
        ReachFailure("TIMEOUT", "hung"),
    ],
)
async def test_transient_errors_retry_with_a_cap(
    harness: Harness, failure: str | ReachFailure
) -> None:
    client = Scripted(failure)
    result = await harness.collector(client).collect(job(S.SEARCH, "dealer"))
    assert result.outcome is ERROR
    retries = harness.config.rate_limits.default.max_retries
    assert len(client.calls) == 1 + retries
    assert len(harness.slept) == retries
    assert len({tuple(call) for call in client.calls}) == 1  # never another backend


async def test_a_retry_can_succeed(harness: Harness) -> None:
    client = Scripted(reply(code="TIMEOUT"), reply())
    result = await harness.collector(client).collect(job(S.SEARCH, "dealer"))
    assert result.outcome is OK
    assert len(client.calls) == 2


async def test_empty_public_page_is_incomplete_and_not_retried(harness: Harness) -> None:
    empty = reply(code="UPSTREAM_BROKEN", attempts=[{"result": "INSUFFICIENT_CONTENT"}])
    client = Scripted(empty)
    result = await harness.collector(client).collect(job(S.REDDIT, POST_URL))
    assert result.outcome is CollectOutcome.INCOMPLETE
    assert len(client.calls) == 1


async def test_rate_limit_pause_is_shared_and_persisted(harness: Harness) -> None:
    client = Scripted(recorded("reddit_search"))
    first = await harness.collector(client).collect(job(S.REDDIT, "photos"))
    assert (first.outcome, first.retry_after_seconds) == (LIMITED, 3600)
    assert len(client.calls) == 1

    # A new process, and another action that uses the same provider.
    later = Scripted()
    harness.now += 600
    for source, target in ((S.SEARCH, "dealer"), (S.LINKEDIN, "photographer")):
        paused = await harness.collector(later).collect(job(source, target))
        assert paused.outcome is LIMITED
        assert paused.retry_after_seconds == pytest.approx(3000)
    # GitHub does not use that provider.
    assert (await harness.collector(later).collect(job(S.GITHUB, "dms"))).outcome is OK
    assert [call[0] for call in later.calls] == ["github"]

    harness.now += 3001
    assert (await harness.collector(later).collect(job(S.SEARCH, "dealer"))).outcome is OK


async def test_stated_wait_is_used(harness: Harness) -> None:
    limited = reply(code="RATE_LIMITED", hint="Wait 42 seconds before retrying this channel.")
    result = await harness.collector(Scripted(limited)).collect(job(S.SEARCH, "dealer"))
    assert result.retry_after_seconds == 42


async def test_missing_setup_disables_the_action(harness: Harness) -> None:
    client = Scripted(reply(code="NEED_SETUP"))
    subject = harness.collector(client)
    for _ in range(2):
        result = await subject.collect(job(S.YOUTUBE, "walkaround"))
        assert result.outcome is UNAVAILABLE
        assert "NEED_SETUP" in result.reason
    assert len(client.calls) == 1


@pytest.mark.parametrize(
    ("robots", "respect", "outcome"),
    [
        ("User-agent: *\nDisallow: /", True, SKIPPED),
        ("User-agent: *\nDisallow: /", False, OK),
        ("", True, OK),
    ],
)
async def test_public_page_reads_follow_robots(
    harness: Harness, robots: str, respect: bool, outcome: CollectOutcome
) -> None:
    harness.robots_text = robots
    harness.config.sources.sources[S.LINKEDIN].respect_robots = respect
    client = Scripted()
    result = await harness.collector(client).collect(job(S.LINKEDIN, JOB_URL))
    assert result.outcome is outcome, result.reason
    assert bool(client.calls) is (outcome is OK)
    assert bool(harness.robots_urls) is respect


# -- through the router ----------------------------------------------------------


class NoBrowser:
    name = "none"

    async def fetch_many(self, urls: Sequence[str], options: object = None) -> list[Any]:
        raise AssertionError(f"a browser was asked for {urls}")

    async def cached(self, url: str, options: object = None) -> None:
        return None

    async def close(self) -> None:
        pass


async def test_router_sends_platform_jobs_here(harness: Harness) -> None:
    client = Scripted(reply([item("https://github.com/o/r")]))
    config = harness.config
    limiter = DomainRateLimiter(config.rate_limits)
    router = Router(
        config,
        ComplianceGuard(config.settings.compliance, config.sources),
        limiter,
        CircuitBreaker(config.rate_limits, limiter),
        NoBrowser(),
        None,
        [harness.collector(client, allow_high_risk=False)],
    )
    result = await router.collect(job(S.WEB, "https://github.com/o/r"))
    assert result.outcome is OK, result.reason
    assert [s.collector for s in result.fallback_trail] == ["agent_reach"]
    assert client.calls[0][:2] == ["github", "read"]
    refused = await router.collect(job(S.WEB, "https://www.linkedin.com/jobs/view/1"))
    assert refused.outcome is SKIPPED
    assert len(client.calls) == 1
