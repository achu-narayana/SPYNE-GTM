import asyncio

import pytest

from spyne_gtm.core.config import AppConfig
from spyne_gtm.core.models import JobStatus, RawDocument, ScrapeJob, SignalType, SourceType
from spyne_gtm.core.queue import JobOutcome, LocalJobQueue, make_job
from spyne_gtm.core.storage import Storage
from spyne_gtm.extractors.signals import find_matches, signal_terms, signals_from_document

DONE = JobStatus.SUCCEEDED


def jobs(*targets: str) -> list[ScrapeJob]:
    return [make_job("p", SourceType.WEB, target) for target in targets]


def test_job_identity_depends_on_the_work() -> None:
    first = make_job("p", SourceType.WEB, "https://a.example", {"since": "7d"})
    assert first.id == make_job("p", SourceType.WEB, "https://a.example", {"since": "7d"}).id
    others = [
        make_job("q", SourceType.WEB, "https://a.example", {"since": "7d"}),
        make_job("p", SourceType.WEB, "https://b.example", {"since": "7d"}),
        make_job("p", SourceType.WEB, "https://a.example"),
        make_job("p", SourceType.SEARCH, "https://a.example", {"since": "7d"}),
    ]
    assert len({first.id, *(job.id for job in others)}) == 5


async def test_a_second_run_repeats_only_unfinished_work(storage: Storage) -> None:
    plan = {
        "ok": DONE,
        "bad": JobStatus.FAILED,
        "no": JobStatus.BLOCKED,
        "skip": JobStatus.SKIPPED,
    }
    ran: list[str] = []

    async def handler(job: ScrapeJob) -> JobOutcome:
        ran.append(job.target)
        return JobOutcome(plan[job.target], "why")

    queue = LocalJobQueue(storage, 2)
    first = await queue.run(jobs(*plan, "ok"), handler)
    assert [r.job.target for r in first] == list(plan)  # duplicates run once
    ran.clear()
    second = await queue.run(jobs(*plan), handler)
    assert ran == ["bad"]
    assert [r.resumed for r in second] == [True, False, True, True]
    assert second[1].job.attempts == 2
    assert [r.outcome.status for r in second] == list(plan.values())
    ran.clear()
    await queue.run(jobs(*plan), handler, resume=False)
    assert sorted(ran) == sorted(plan)


async def test_a_raising_job_does_not_stop_the_others(storage: Storage) -> None:
    async def handler(job: ScrapeJob) -> JobOutcome:
        if job.target == "boom":
            raise RuntimeError("broke")
        return JobOutcome(DONE)

    reports = await LocalJobQueue(storage).run(jobs("boom", "fine"), handler)
    assert [r.outcome.status for r in reports] == [JobStatus.FAILED, DONE]
    stored = await storage.get_job(reports[0].job.id)
    assert stored is not None
    assert stored.last_error == "RuntimeError: broke"


async def test_concurrency_is_limited(storage: Storage) -> None:
    active = peak = 0

    async def handler(_job: ScrapeJob) -> JobOutcome:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.2)  # long enough for the other jobs to start
        active -= 1
        return JobOutcome(DONE)

    await LocalJobQueue(storage, 3).run(jobs(*"abcdefgh"), handler)
    assert peak == 3
    with pytest.raises(ValueError, match="at least 1"):
        LocalJobQueue(storage, 0)


async def test_an_interrupted_run_resumes(storage: Storage) -> None:
    started = asyncio.Event()

    async def hang(_job: ScrapeJob) -> JobOutcome:
        started.set()
        await asyncio.sleep(60)
        return JobOutcome(DONE)

    queue = LocalJobQueue(storage, 1)
    task = asyncio.ensure_future(queue.run(jobs("a", "b"), hang))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert [j.status for j in await storage.list_jobs(JobStatus.RUNNING)]

    async def finish(_job: ScrapeJob) -> JobOutcome:
        return JobOutcome(DONE)

    reports = await queue.run(jobs("a", "b"), finish)
    assert [r.outcome.status for r in reports] == [DONE, DONE]
    assert not await storage.list_jobs(JobStatus.RUNNING)


# -- signals -------------------------------------------------------------------


def test_phrases_match_whole_words_with_hyphens_and_plurals() -> None:
    terms = {SignalType.PAIN_POINT: ["stock photo", "photo turnaround"]}
    assert find_matches("", "Their Stock-Photos look poor", terms)
    assert find_matches("", "photo\nturnaround is slow", terms)
    assert not find_matches("", "livestock photography", terms)
    assert not find_matches("", "anything", {SignalType.PAIN_POINT: ["", "  "]})


def test_hiring_needs_context_outside_job_listings(config: AppConfig) -> None:
    terms = signal_terms(config.icp)
    chat = "I was an inventory manager for years."
    assert find_matches("", chat, terms) == []
    assert find_matches("", chat, terms, job_listing=True)
    assert find_matches("", "We are hiring an inventory manager", terms)


def test_title_match_wins_and_links_are_not_quoted() -> None:
    terms = {SignalType.EXPANSION: ["grand opening"]}
    (title,) = find_matches("Grand opening", "grand opening later", terms)
    assert title.in_title
    body = "[Home](https://x.example/grand-opening) Join our grand opening on Friday."
    (match,) = find_matches("News", body, terms)
    assert match.snippet == "Home Join our grand opening on Friday."
    assert find_matches("", "[Home](https://x.example/grand-opening)", terms) == []


def test_linkedin_listing_names_the_company(config: AppConfig) -> None:
    document = RawDocument(
        url="https://www.linkedin.com/jobs/view/1",
        source=SourceType.LINKEDIN,
        title="Acme Auto Group hiring Automotive Photographer in Austin, TX | LinkedIn",
        content_markdown="Shoot vehicles.",
        html_hash="h",
        collector_used="agent_reach:public-web",
        confidence=0.5,
    )
    (signal,) = signals_from_document(document, signal_terms(config.icp), job_listing=True)
    assert signal.type is SignalType.HIRING
    assert signal.company_name == "Acme Auto Group"
    assert signal.company_domain is None
    assert signal.published_at is None
    assert (signal.strength, signal.confidence) == (0.8, 0.45)


def test_competitors_come_from_the_configuration(config: AppConfig) -> None:
    config.icp.competitors = ["PhotoRival"]
    (match,) = find_matches("", "We moved to photorival last year", signal_terms(config.icp))
    assert match.type is SignalType.COMPETITOR_MENTION
