"""Commands for the agent layer. JSON on standard output, logs on standard error.

Model mode for every command: ``--model auto`` (keyed free providers, falling back to the
template), ``--model fake`` (offline stand-in model) or ``--model none`` (template only).
"""

import asyncio
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Annotated, Any, Literal, TypeVar

import typer

from spyne_gtm.cli_gtm import DEFAULT_LEADS, _config, emit
from spyne_gtm.core.config import AppConfig, ConfigError
from spyne_gtm.crm.base import CrmRefused

T = TypeVar("T")
ModelMode = Annotated[
    Literal["auto", "fake", "none"],
    typer.Option("--model", help="auto: free providers with keys; fake: offline; none: template."),
]
LocalCrm = Annotated[bool, typer.Option("--local-crm", help="Use the CRM table in the database.")]

campaign_app = typer.Typer(no_args_is_help=True, help="Draft and send first emails.")
approvals_app = typer.Typer(no_args_is_help=True, help="Review drafts waiting for a person.")
inbox_app = typer.Typer(no_args_is_help=True, help="Process replies.")
suppress_app = typer.Typer(no_args_is_help=True, help="Never-contact list.")
kill_app = typer.Typer(no_args_is_help=True, help="Stop all sending at once.")
autonomy_app = typer.Typer(no_args_is_help=True, help="Earned auto-send.")
llm_app = typer.Typer(no_args_is_help=True, help="Model providers.")
autopilot_app = typer.Typer(no_args_is_help=True, help="Run the whole loop.")


def run_agents(
    config: AppConfig,
    work: Callable[[Any], Awaitable[T]],
    *,
    model: str = "auto",
    local_crm: bool = False,
) -> T:
    from spyne_gtm.agents.runtime import agent_runtime

    async def go() -> T:
        async with agent_runtime(config, model_mode=model, local_crm=local_crm) as rt:
            return await work(rt)

    try:
        return asyncio.run(go())
    except (LookupError, CrmRefused, ConfigError, OSError, ValueError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None


# -- campaign -------------------------------------------------------------------


@campaign_app.command("run")
def campaign_run(
    context: typer.Context,
    tiers: Annotated[str, typer.Option(help="Comma-separated tiers to contact.")] = "A,B",
    limit: Annotated[int | None, typer.Option(min=1, help="Most leads this run.")] = None,
    model: ModelMode = "auto",
    local_crm: LocalCrm = False,
) -> None:
    """Draft a first email for each scored lead. Drafts wait for approval unless autonomy allows."""
    from spyne_gtm.agents.campaign import run_campaign

    config = _config(context)
    wanted = tuple(t.strip().upper() for t in tiers.split(",") if t.strip())
    runs = run_agents(
        config,
        lambda rt: run_campaign(rt, tiers=wanted, limit=limit),
        model=model,
        local_crm=local_crm,
    )
    emit([run.__dict__ for run in runs])


# -- approvals -----------------------------------------------------------------


@approvals_app.command("list")
def approvals_list(context: typer.Context) -> None:
    config = _config(context)

    async def work(rt: Any) -> list[dict[str, Any]]:
        rows = await rt.outreach.drafts(status="awaiting_approval")
        return [
            {
                "draft_id": r.id,
                "domain": r.domain,
                "kind": r.kind,
                "writer": r.writer,
                "subject": r.content.subject,
            }
            for r in rows
        ]

    emit(run_agents(config, work, model="none"))


@approvals_app.command("show")
def approvals_show(context: typer.Context, draft_id: int) -> None:
    """The draft, its evidence and what the checks said."""
    config = _config(context)

    async def work(rt: Any) -> dict[str, Any]:
        row = await rt.outreach.draft(draft_id)
        if row is None:
            raise LookupError(f"no draft {draft_id}")
        evidence = {e.id: e.model_dump() for e in await rt.gtm.leads.evidence(row.domain)}
        content = row.content
        return {
            "draft_id": row.id,
            "domain": row.domain,
            "status": row.status,
            "writer": row.writer,
            "subject": content.subject,
            "body": content.body,
            "sentences": [
                {
                    **s.model_dump(),
                    "sources": [evidence.get(i, {}).get("fact") for i in s.evidence_ids]
                    + ([rt.settings.claims.get(s.claim_id)] if s.claim_id else []),
                }
                for s in content.sentences
            ],
            "fact_check": json.loads(row.grounding_json),
            "critic": json.loads(row.critic_json) if row.critic_json else None,
        }

    emit(run_agents(config, work, model="none"))


def _decide(
    context: typer.Context, draft_id: int, decision: dict[str, Any], local_crm: bool
) -> None:
    from spyne_gtm.agents.campaign import decide

    config = _config(context)
    result = run_agents(
        config,
        lambda rt: decide(rt, draft_id, decision),  # type: ignore[arg-type]
        model="none",
        local_crm=local_crm,
    )
    emit(result.__dict__)


@approvals_app.command("approve")
def approvals_approve(context: typer.Context, draft_id: int, local_crm: LocalCrm = False) -> None:
    """Approve the exact draft shown. It then goes through the safety gate."""
    _decide(context, draft_id, {"decision": "approved", "by": "cli"}, local_crm)


@approvals_app.command("reject")
def approvals_reject(
    context: typer.Context,
    draft_id: int,
    reason: Annotated[str, typer.Option(help="Why.")] = "",
    factual: Annotated[bool, typer.Option(help="The draft stated something untrue.")] = False,
    local_crm: LocalCrm = False,
) -> None:
    _decide(
        context,
        draft_id,
        {"decision": "rejected", "by": "cli", "reason": reason, "factual": factual},
        local_crm,
    )


@approvals_app.command("edit")
def approvals_edit(
    context: typer.Context,
    draft_id: int,
    file: Annotated[Path, typer.Option(help="JSON with subject and sentences.")],
    local_crm: LocalCrm = False,
) -> None:
    """Replace the draft with your edit. The edit is fact-checked again before it can be sent."""
    content = json.loads(file.read_text(encoding="utf-8"))
    _decide(context, draft_id, {"decision": "edited", "by": "cli", "content": content}, local_crm)


# -- inbox ----------------------------------------------------------------------


@inbox_app.command("ingest")
def inbox_ingest(
    context: typer.Context,
    folder: Annotated[Path, typer.Argument(help="Folder of .eml replies.")] = Path("data/inbox"),
    model: ModelMode = "auto",
    local_crm: LocalCrm = False,
) -> None:
    from spyne_gtm.agents.campaign import ingest_inbox

    config = _config(context)
    emit(run_agents(config, lambda rt: ingest_inbox(rt, folder), model=model, local_crm=local_crm))


@inbox_app.command("fetch")
def inbox_fetch(
    context: typer.Context,
    folder: Annotated[Path, typer.Argument(help="Where to save the replies.")] = Path("data/inbox"),
    ingest: Annotated[bool, typer.Option(help="Process them straight away.")] = True,
    model: ModelMode = "auto",
    local_crm: LocalCrm = False,
) -> None:
    """Copy replies to our test emails from the mailbox (read-only), then process them."""
    from spyne_gtm.agents.campaign import ingest_inbox
    from spyne_gtm.outreach.mailbox import fetch_replies_async

    config = _config(context)
    s = config.secrets
    if not (s.smtp_user and s.smtp_password):
        typer.echo("error: set GTM_SMTP_USER and GTM_SMTP_PASSWORD in .env", err=True)
        raise typer.Exit(2)
    user, password = s.smtp_user, s.smtp_password.get_secret_value().replace(" ", "")

    async def work(rt: Any) -> dict[str, Any]:
        ids = {row.message_id for row in await rt.outreach.outbox()}
        saved = await fetch_replies_async(
            host=s.imap_host or "imap.gmail.com",
            user=user,
            password=password,
            our_message_ids=ids,
            folder=folder,
        )
        result: dict[str, Any] = {"new_replies": len(saved)}
        if ingest:
            result["processed"] = await ingest_inbox(rt, folder, synthetic=False)
        return result

    emit(run_agents(config, work, model=model, local_crm=local_crm))


@inbox_app.command("simulate")
def inbox_simulate(
    context: typer.Context,
    folder: Annotated[Path, typer.Argument()] = Path("data/inbox"),
) -> None:
    """Write invented replies to every email in the outbox (demo only)."""
    from spyne_gtm.sales.synthetic_replies import write_replies

    config = _config(context)

    async def work(rt: Any) -> list[str]:
        return [str(p) for p in write_replies(await rt.outreach.outbox(), folder)]

    emit(run_agents(config, work, model="none"))


# -- suppression, kill, autonomy -------------------------------------------------


@suppress_app.command("add")
def suppress_add(
    context: typer.Context,
    value: Annotated[str, typer.Argument(help="An address or a whole domain.")],
    reason: Annotated[str, typer.Option()] = "manual",
) -> None:
    config = _config(context)
    run_agents(config, lambda rt: rt.outreach.suppress(value, reason), model="none")
    emit({"suppressed": value.lower(), "reason": reason})


@suppress_app.command("list")
def suppress_list(context: typer.Context) -> None:
    config = _config(context)

    async def work(rt: Any) -> list[dict[str, str]]:
        return [{"value": r.value, "reason": r.reason} for r in await rt.outreach.suppressions()]

    emit(run_agents(config, work, model="none"))


@kill_app.command("on")
def kill_on(context: typer.Context) -> None:
    from spyne_gtm.outreach.safety import KILL_SETTING

    config = _config(context)
    run_agents(config, lambda rt: rt.outreach.set_setting(KILL_SETTING, "on"), model="none")
    emit({"kill_switch": "on"})


@kill_app.command("off")
def kill_off(context: typer.Context) -> None:
    from spyne_gtm.outreach.safety import KILL_SETTING

    config = _config(context)
    run_agents(config, lambda rt: rt.outreach.set_setting(KILL_SETTING, "off"), model="none")
    emit({"kill_switch": "off", "note": "a data/KILL file, if present, still stops sending"})


def _status(s: Any) -> dict[str, Any]:
    return {"level": s.level, "eligible": s.eligible, "missing": s.reasons, "stats": s.stats}


@autonomy_app.command("status")
def autonomy_status(context: typer.Context) -> None:
    config = _config(context)
    emit(_status(run_agents(config, lambda rt: rt.autonomy.status(), model="none")))


@autonomy_app.command("unlock")
def autonomy_unlock(context: typer.Context) -> None:
    """Turn on level 1 auto-send. Refused unless every quality target is met."""
    config = _config(context)
    status = run_agents(config, lambda rt: rt.autonomy.unlock(), model="none")
    emit(_status(status))
    if status.level < 1:
        raise typer.Exit(1)


@autonomy_app.command("lock")
def autonomy_lock(context: typer.Context) -> None:
    config = _config(context)
    run_agents(config, lambda rt: rt.autonomy.lock(), model="none")
    emit({"level": 0})


# -- report, llm, autopilot ----------------------------------------------------


def report_command(context: typer.Context, model: ModelMode = "auto") -> None:
    """Funnel, gate refusals, autonomy and model usage."""
    from spyne_gtm.agents.campaign import report

    config = _config(context)
    emit(run_agents(config, report, model=model))


@llm_app.command("check")
def llm_check(context: typer.Context) -> None:
    """Which configured models have keys. Sends one tiny request per task route (uses quota)."""
    from pydantic import BaseModel

    from spyne_gtm.agents.writer import WRITER_SYSTEM  # noqa: F401  (loads the router)
    from spyne_gtm.llm.router import Outcome

    class Ping(BaseModel):
        ok: bool

    config = _config(context)

    async def work(rt: Any) -> dict[str, Any]:
        if rt.router is None:
            return {"available": False, "detail": "no provider key in .env; templates will be used"}
        result: dict[str, Any] = {"available": True}
        for task in rt.router.routes.routes:
            usable = [f"{c.provider}/{c.model}" for c, _ in rt.router.usable(task)]
            outcome: Outcome[Ping] = await rt.router.complete(
                task, "Health check.", 'Reply with {"ok": true}.', Ping, prompt_version="ping"
            )
            result[task] = {
                "usable": usable,
                "status": outcome.status.value,
                "answered_by": outcome.model,
                "attempts": list(outcome.attempts),
            }
        return result

    emit(run_agents(config, work))


@llm_app.command("usage")
def llm_usage(context: typer.Context) -> None:
    from spyne_gtm.llm.quota import QuotaTracker

    config = _config(context)

    async def work(rt: Any) -> list[dict[str, Any]]:
        return [u.__dict__ for u in await QuotaTracker(rt.gtm.database).usage_last_day()]

    emit(run_agents(config, work, model="none"))


@autopilot_app.command("run")
def autopilot_run(
    context: typer.Context,
    leads: Annotated[
        Path, typer.Option(help="Leads file to load if none are loaded.")
    ] = DEFAULT_LEADS,
    inbox: Annotated[Path | None, typer.Option(help="Folder of replies to process.")] = None,
    tiers: Annotated[str, typer.Option()] = "A,B",
    model: ModelMode = "auto",
    local_crm: LocalCrm = False,
) -> None:
    """Load, score, sync, draft, send what autonomy allows, process replies, report."""
    from spyne_gtm.agents.campaign import ingest_inbox, report, run_campaign
    from spyne_gtm.crm.base import CrmCompany, GtmStage

    config = _config(context)
    wanted = tuple(t.strip().upper() for t in tiers.split(",") if t.strip())

    async def work(rt: Any) -> dict[str, Any]:
        steps: dict[str, Any] = {}
        if not await rt.gtm.leads.domains():
            steps["loaded"] = await rt.gtm.leads.load(leads)
        scored = await rt.gtm.leads.score_all(rt.gtm.rules)
        steps["scored"] = len(scored)
        synced = 0
        for row in await rt.gtm.leads.all_leads():
            company = await rt.gtm.storage.get_company(row.domain)
            if company is None:
                continue
            try:
                await rt.gtm.crm.upsert_company(
                    CrmCompany(
                        domain=row.domain,
                        name=company.name[:200],
                        stage=GtmStage(row.stage),
                        icp_score=row.score,
                        icp_tier=row.tier,
                    )
                )
                synced += 1
            except Exception as exc:  # CRM is a copy; keep going
                steps.setdefault("crm_errors", []).append(str(exc)[:120])
        steps["crm_synced"] = synced
        steps["campaign"] = [r.__dict__ for r in await run_campaign(rt, tiers=wanted)]
        if inbox is not None and inbox.exists():
            steps["inbox"] = await ingest_inbox(rt, inbox)
        steps["report"] = await report(rt)
        return steps

    emit(run_agents(config, work, model=model, local_crm=local_crm))


eval_app = typer.Typer(no_args_is_help=True, help="Labelled test sets for the agents.")


@eval_app.command("run")
def eval_run(
    context: typer.Context,
    data: Annotated[Path, typer.Option(help="Folder with the eval files.")] = Path("evals/data"),
    model: ModelMode = "auto",
) -> None:
    """Run the evals. Passing is required before autonomy can be unlocked."""
    from spyne_gtm.evals.runner import run_evals

    config = _config(context)
    result = run_agents(config, lambda rt: run_evals(rt, data), model=model)
    emit(result)
    if not result["passed"]:
        raise typer.Exit(1)


exa_app = typer.Typer(no_args_is_help=True, help="Exa web search (discovery only).")


@exa_app.command("search")
def exa_search(
    context: typer.Context,
    query: str,
    limit: Annotated[int, typer.Option(min=1, max=25)] = 10,
) -> None:
    """Search the public web with Exa. Results are for review; nothing is contacted."""
    from spyne_gtm.research.exa import ExaClient, ExaError

    config = _config(context)
    key = config.secrets.exa_api_key
    if key is None:
        typer.echo("error: set EXA_API_KEY in .env", err=True)
        raise typer.Exit(2)

    async def go() -> list[dict[str, Any]]:
        client = ExaClient(key)
        try:
            return [r.model_dump() for r in await client.search(query, num_results=limit)]
        finally:
            await client.aclose()

    try:
        emit(asyncio.run(go()))
    except ExaError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from None


daily_app = typer.Typer(no_args_is_help=True, help="The daily autopilot and digest.")
followups_app = typer.Typer(no_args_is_help=True, help="Follow-ups after a first email.")
meetings_app = typer.Typer(no_args_is_help=True, help="Booked demos.")
groups_app = typer.Typer(no_args_is_help=True, help="Dealer groups.")
experiments_app = typer.Typer(no_args_is_help=True, help="Subject-line A/B test.")
training_app = typer.Typer(no_args_is_help=True, help="Training data for fine-tuning.")


@daily_app.command("run")
def daily_run(
    context: typer.Context,
    skip_discover: Annotated[bool, typer.Option(help="No web search for new dealers.")] = False,
    skip_audit: Annotated[bool, typer.Option(help="No website audits.")] = False,
    skip_watch: Annotated[bool, typer.Option(help="No website watch.")] = False,
    skip_campaign: Annotated[bool, typer.Option(help="No new first emails.")] = False,
    model: ModelMode = "auto",
    local_crm: LocalCrm = False,
) -> None:
    """Find, audit, score, group, watch, sync, draft, follow up, then write the digest."""
    from spyne_gtm.agents.daily import run_daily

    config = _config(context)
    result = run_agents(
        config,
        lambda rt: run_daily(
            rt,
            discover=not skip_discover,
            audit=not skip_audit,
            watch=not skip_watch,
            campaign=not skip_campaign,
        ),
        model=model,
        local_crm=local_crm,
    )
    result.pop("report", None)
    emit(result)


@followups_app.command("run")
def followups_run(context: typer.Context, local_crm: LocalCrm = False) -> None:
    """Draft follow-ups that are due. Each waits for approval."""
    from spyne_gtm.agents.followups import run_followups

    config = _config(context)
    emit(run_agents(config, run_followups, model="none", local_crm=local_crm))


@meetings_app.command("book")
def meetings_book(
    context: typer.Context,
    domain: str,
    when: Annotated[str, typer.Option(help="Date and time, e.g. 2026-12-03T15:00")],
    note: Annotated[str, typer.Option()] = "",
    local_crm: LocalCrm = False,
) -> None:
    """Record a booked demo: lead stage, CRM deal "demo booked", and a task at that time."""
    from datetime import UTC, datetime

    from spyne_gtm.agents.campaign import book_meeting

    config = _config(context)
    moment = datetime.fromisoformat(when)
    moment = moment if moment.tzinfo else moment.replace(tzinfo=UTC)
    emit(
        run_agents(
            config,
            lambda rt: book_meeting(rt, domain, moment, note),
            model="none",
            local_crm=local_crm,
        )
    )


@groups_app.command("list")
def groups_list(context: typer.Context) -> None:
    """Rebuild and show dealer groups (shared phone or shared outside email domain)."""
    from spyne_gtm.sales.groups import GroupStore

    config = _config(context)

    async def work(rt: Any) -> list[dict[str, Any]]:
        store = GroupStore(rt.gtm.database)
        companies = [
            c
            for row in await rt.gtm.leads.all_leads()
            if (c := await rt.gtm.storage.get_company(row.domain)) is not None
        ]
        await store.rebuild(companies)
        groups: dict[str, dict[str, Any]] = {}
        for domain, row in (await store.all()).items():
            entry = groups.setdefault(
                row.group_id, {"group": row.group_name, "members": [], "why": row.reason}
            )
            entry["members"].append(domain)
        return list(groups.values())

    emit(run_agents(config, work, model="none"))


def _experiment(rt: Any) -> Any:
    from spyne_gtm.outreach.experiments import SubjectExperiment

    test = rt.settings.experiments.subject_lines
    if test is None:
        raise LookupError("no subject-line test in config/gtm.yaml")
    return SubjectExperiment(test, rt.outreach)


def _test_status(status: Any) -> dict[str, Any]:
    return {
        "winner": status.winner,
        "ready": status.ready,
        "reason": status.reason,
        "variants": [
            {
                "variant": v.variant,
                "subject": v.subject,
                "sent": v.sent,
                "positive": v.positive,
                "rate": round(v.rate, 3),
            }
            for v in status.variants
        ],
        "notes": status.notes,
    }


@experiments_app.command("status")
def experiments_status(context: typer.Context) -> None:
    config = _config(context)
    emit(_test_status(run_agents(config, lambda rt: _experiment(rt).status(), model="none")))


@experiments_app.command("promote")
def experiments_promote(context: typer.Context) -> None:
    """Keep the leading subject for new companies, only if the data supports it."""
    config = _config(context)
    status = run_agents(config, lambda rt: _experiment(rt).promote(), model="none")
    emit(_test_status(status))
    if not status.ready:
        raise typer.Exit(1)


@training_app.command("export")
def training_export(
    context: typer.Context,
    out: Annotated[Path, typer.Option()] = Path("data/training/replies.jsonl"),
    evals: Annotated[Path, typer.Option(help="Labelled eval replies.")] = Path(
        "evals/data/replies.jsonl"
    ),
) -> None:
    """Labelled replies (eval set plus model- or person-labelled replies) for the notebook."""
    from spyne_gtm.evals.training import export_training

    config = _config(context)
    counts = run_agents(config, lambda rt: export_training(rt, evals, out), model="none")
    emit({"file": str(out), **counts})


def serve_command(
    context: typer.Context,
    port: Annotated[int, typer.Option(min=1024, max=65535)] = 8000,
    host: Annotated[str, typer.Option(help="127.0.0.1 (this machine) or 0.0.0.0 (a server).")] = (
        "127.0.0.1"
    ),
    open_browser: Annotated[
        bool, typer.Option("--open", help="Open the platform in a browser.")
    ] = False,
) -> None:
    """Start the platform on this machine only: the API, plus the frontend once it is built."""
    import threading
    import webbrowser

    import uvicorn

    from spyne_gtm.api.app import create_app

    state = context.find_root().obj
    config = _config(context)
    if host not in {"127.0.0.1", "localhost", "::1"} and config.secrets.app_password is None:
        typer.echo("error: set GTM_APP_PASSWORD before serving beyond this machine", err=True)
        raise typer.Exit(2)
    url = f"http://127.0.0.1:{port}/"
    typer.echo(f"Spyne GTM platform: {url} (API under {url}api/). Press Ctrl+C to stop.", err=True)
    if open_browser:
        threading.Timer(1.5, webbrowser.open, args=(url,)).start()
    uvicorn.run(
        create_app(getattr(state, "config_dir", None)),
        host=host,
        port=port,
        log_level="warning",
        proxy_headers=True,
    )


def register(app: typer.Typer) -> None:
    app.add_typer(campaign_app, name="campaign")
    app.add_typer(approvals_app, name="approvals")
    app.add_typer(inbox_app, name="inbox")
    app.add_typer(suppress_app, name="suppress")
    app.add_typer(kill_app, name="kill")
    app.add_typer(autonomy_app, name="autonomy")
    app.add_typer(llm_app, name="llm")
    app.add_typer(autopilot_app, name="autopilot")
    app.command("report")(report_command)
    app.add_typer(eval_app, name="eval")
    app.add_typer(exa_app, name="exa")
    app.add_typer(daily_app, name="daily")
    app.add_typer(followups_app, name="followups")
    app.add_typer(meetings_app, name="meetings")
    app.add_typer(groups_app, name="groups")
    app.add_typer(experiments_app, name="experiments")
    app.add_typer(training_app, name="training")
    app.command("serve")(serve_command)
