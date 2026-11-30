"""Commands for the GTM layer: leads and CRM. Output is JSON on standard output."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Annotated, Any, TypeVar

import typer

from spyne_gtm.core.config import AppConfig, ConfigError, load_config
from spyne_gtm.core.log import configure_logging
from spyne_gtm.crm.base import CrmCompany, CrmRefused, GtmStage
from spyne_gtm.sales.services import GtmServices, gtm_services
from spyne_gtm.sales.store import LeadFileError

T = TypeVar("T")
DEFAULT_LEADS = Path("data_synthetic/leads.jsonl")

leads_app = typer.Typer(no_args_is_help=True, help="Load, score and list leads.")
crm_app = typer.Typer(no_args_is_help=True, help="Check and fill the CRM.")
LocalCrmOption = Annotated[
    bool, typer.Option("--local-crm", help="Use the CRM table in the project database.")
]


def _fail(message: str) -> typer.Exit:
    typer.echo(f"error: {message}", err=True)
    return typer.Exit(2)


def _config(context: typer.Context) -> AppConfig:
    state = context.find_root().obj
    try:
        config = load_config(getattr(state, "config_dir", None))
    except ConfigError as exc:
        raise _fail(str(exc)) from None
    configure_logging(
        config.settings.logging.level, json_output=config.settings.logging.json_output
    )
    return config


def run_gtm(
    config: AppConfig, work: Callable[[GtmServices], Awaitable[T]], *, local_crm: bool = False
) -> T:
    async def go() -> T:
        async with gtm_services(config, local_crm=local_crm) as services:
            return await work(services)

    try:
        return asyncio.run(go())
    except (LeadFileError, CrmRefused, ConfigError, OSError) as exc:
        raise _fail(str(exc)) from None


def emit(value: Any) -> None:
    typer.echo(json.dumps(value, indent=2, ensure_ascii=False, default=str))


@leads_app.command("load")
def leads_load(
    context: typer.Context,
    path: Annotated[Path, typer.Argument(help="JSONL file of leads.")] = DEFAULT_LEADS,
) -> None:
    """Load leads (company and signals per line). Compliance rules apply on save."""
    config = _config(context)
    count = run_gtm(config, lambda s: s.leads.load(path))
    emit({"loaded": count, "file": str(path)})


@leads_app.command("adopt")
def leads_adopt(context: typer.Context) -> None:
    """Make leads of companies already in the database (from discover or audit-site)."""
    config = _config(context)
    emit({"adopted": run_gtm(config, lambda s: s.leads.adopt_companies())})


@leads_app.command("score")
def leads_score(context: typer.Context) -> None:
    """Score every lead with the rules in config/scoring.yaml. No model is used."""
    config = _config(context)
    results = run_gtm(config, lambda s: s.leads.score_all(s.rules))
    tiers: dict[str, int] = {}
    for result in results:
        tiers[result.tier] = tiers.get(result.tier, 0) + 1
    emit(
        {
            "scored": len(results),
            "tiers": dict(sorted(tiers.items())),
            "disqualified": sum(1 for r in results if r.disqualified),
            "flagged": [r.domain for r in results if r.flags],
        }
    )


@leads_app.command("list")
def leads_list(
    context: typer.Context,
    stage: Annotated[GtmStage | None, typer.Option(help="Only this stage.")] = None,
) -> None:
    config = _config(context)
    rows = run_gtm(config, lambda s: s.leads.all_leads(stage=stage))
    emit([{"domain": r.domain, "stage": r.stage, "tier": r.tier, "score": r.score} for r in rows])


@leads_app.command("show")
def leads_show(context: typer.Context, domain: str) -> None:
    """Score, reasons and evidence for one lead."""
    config = _config(context)

    async def work(s: GtmServices) -> dict[str, Any]:
        row = await s.leads.get(domain)
        if row is None:
            raise _fail(f"no lead {domain}")
        score = await s.leads.score(domain)
        return {
            "domain": domain,
            "stage": row.stage,
            "score": score.model_dump() if score else None,
            "evidence": [e.model_dump() for e in await s.leads.evidence(domain)],
        }

    emit(run_gtm(config, work))


@crm_app.command("check")
def crm_check(context: typer.Context, local_crm: LocalCrmOption = False) -> None:
    config = _config(context)
    health = run_gtm(config, lambda s: s.crm.check(), local_crm=local_crm)
    emit(health.model_dump())
    if not health.ok:
        raise typer.Exit(1)


@crm_app.command("sync")
def crm_sync(context: typer.Context, local_crm: LocalCrmOption = False) -> None:
    """Copy every lead's name, stage and score to the CRM."""
    config = _config(context)

    async def work(s: GtmServices) -> dict[str, Any]:
        synced, failed = 0, []
        for row in await s.leads.all_leads():
            company = await s.storage.get_company(row.domain)
            if company is None:
                continue
            try:
                await s.crm.upsert_company(
                    CrmCompany(
                        domain=row.domain,
                        name=company.name[:200],
                        stage=GtmStage(row.stage),
                        icp_score=row.score,
                        icp_tier=row.tier,
                    )
                )
                synced += 1
            except Exception as exc:  # one bad record must not stop the rest
                failed.append({"domain": row.domain, "error": str(exc)[:200]})
        return {"crm": s.crm.name, "synced": synced, "failed": failed}

    result = run_gtm(config, work, local_crm=local_crm)
    emit(result)
    if result["failed"]:
        raise typer.Exit(1)
