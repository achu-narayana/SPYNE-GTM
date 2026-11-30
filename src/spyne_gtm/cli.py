"""The ``gtm`` command. Results are JSON on standard output; logs go to standard error.

Exit codes: 0 success, 1 the work did not succeed, 2 wrong usage or configuration.
"""

import asyncio
import json
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, TypeVar

import typer
from pydantic import BaseModel

from spyne_gtm.cli_agents import register as register_agent_commands
from spyne_gtm.cli_gtm import crm_app, leads_app
from spyne_gtm.cli_watch import register as register_watch_commands
from spyne_gtm.core.config import AppConfig, ConfigError, load_config
from spyne_gtm.core.log import configure_logging
from spyne_gtm.core.models import JobStatus, SourceType
from spyne_gtm.core.queue import JobReport
from spyne_gtm.core.storage import RecordKind
from spyne_gtm.pipelines.batch import PIPELINES, InputError, build_jobs, read_rows, run_batch
from spyne_gtm.pipelines.contact_discovery import discover_contacts
from spyne_gtm.pipelines.dealer_discovery import discover as discover_dealers
from spyne_gtm.pipelines.dealer_site_audit import audit_site
from spyne_gtm.pipelines.runtime import Services, build_services
from spyne_gtm.pipelines.signal_monitor import SignalResult, monitor_signals

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    pretty_exceptions_show_locals=False,  # locals can hold secrets
    help="Scraping and signal collection for dealer research.",
)
T = TypeVar("T")

AllowHighRisk = Annotated[
    bool,
    typer.Option(
        "--allow-high-risk",
        help="Allow LinkedIn, Facebook, Instagram and X, which carry terms-of-service risk.",
    ),
]
Limit = Annotated[int, typer.Option(min=1, max=50, help="Most results to return.")]
Since = Annotated[str | None, typer.Option(help="Only items newer than this: 24h, 7d, 2w.")]


@dataclass
class _State:
    config_dir: Path | None = None


@app.callback()
def main(
    context: typer.Context,
    config_dir: Annotated[
        Path | None, typer.Option(help="Folder with the YAML files (default: ./config).")
    ] = None,
) -> None:
    for stream in (sys.stdout, sys.stderr):
        # Windows consoles and pipes may default to an encoding that lacks characters.
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    context.obj = _State(config_dir)


def _fail(message: str) -> typer.Exit:
    typer.echo(f"error: {message}", err=True)
    return typer.Exit(2)


def _config(context: typer.Context) -> AppConfig:
    try:
        config = load_config(context.obj.config_dir)
    except ConfigError as exc:
        raise _fail(str(exc)) from None
    configure_logging(
        config.settings.logging.level, json_output=config.settings.logging.json_output
    )
    return config


def _require_contact(config: AppConfig) -> None:
    """Websites are only crawled by a crawler that says who runs it."""
    if not config.has_contact_in_user_agent:
        raise _fail(
            "set a contact URL or business mailbox in user_agent (config/settings.yaml or "
            "GTM_USER_AGENT) before crawling websites"
        )


def _run(
    config: AppConfig,
    work: Callable[[Services], Awaitable[T]],
    *,
    allow_high_risk: bool = False,
) -> T:
    async def go() -> T:
        async with build_services(config, allow_high_risk=allow_high_risk) as services:
            return await work(services)

    try:
        return asyncio.run(go())
    except (InputError, OSError, ValueError) as exc:
        raise _fail(str(exc)) from None


def _emit(value: Any) -> None:
    if isinstance(value, BaseModel):
        typer.echo(value.model_dump_json(indent=2))
    else:
        typer.echo(json.dumps(value, indent=2, ensure_ascii=False, default=str))


def _finish(result: Any) -> None:
    _emit(result)
    if result.status is not JobStatus.SUCCEEDED:
        raise typer.Exit(1)


@app.command()
def discover(
    context: typer.Context,
    query: Annotated[
        str | None, typer.Option(help="Search text. Without it, queries come from icp.yaml.")
    ] = None,
    limit: Limit = 10,
    max_queries: Annotated[int, typer.Option(min=1, help="Most ICP queries to run.")] = 3,
) -> None:
    """Find candidate companies by web search."""
    config = _config(context)
    _finish(
        _run(
            config,
            lambda s: discover_dealers(s, query, limit=limit, max_queries=max_queries),
        )
    )


@app.command("audit-site")
def audit_site_command(
    context: typer.Context,
    url: Annotated[str, typer.Argument(help="The dealer's website.")],
) -> None:
    """Audit one website: contacts, inventory, photos and technology."""
    config = _config(context)
    _require_contact(config)
    _finish(_run(config, lambda s: audit_site(s, url)))


@app.command("contacts")
def contacts_command(
    context: typer.Context,
    url: Annotated[str, typer.Argument(help="The company's website.")],
) -> None:
    """List publicly listed business contacts from one website."""
    config = _config(context)
    _require_contact(config)
    _finish(_run(config, lambda s: discover_contacts(s, url)))


def _signals(
    context: typer.Context,
    source: SourceType,
    query: str,
    *,
    since: str | None,
    limit: int,
    location: str | None,
    allow_high_risk: bool,
) -> None:
    config = _config(context)

    async def work(services: Services) -> SignalResult:
        return await monitor_signals(
            services, source, query, since=since, limit=limit, location=location
        )

    _finish(_run(config, work, allow_high_risk=allow_high_risk))


@app.command()
def signals(
    context: typer.Context,
    source: Annotated[SourceType, typer.Option(help="search or a platform.")],
    query: Annotated[str, typer.Option(help="Search text.")],
    since: Since = None,
    limit: Limit = 10,
    allow_high_risk: AllowHighRisk = False,
) -> None:
    """Search one source and keep results that carry a buying signal."""
    _signals(
        context,
        source,
        query,
        since=since,
        limit=limit,
        location=None,
        allow_high_risk=allow_high_risk,
    )


class JobSource(StrEnum):
    LINKEDIN = "linkedin"


@app.command()
def jobs(
    context: typer.Context,
    keywords: Annotated[str, typer.Option(help="Job title or keywords.")],
    source: Annotated[JobSource, typer.Option(help="Job board.")] = JobSource.LINKEDIN,
    location: Annotated[str | None, typer.Option(help="City or country.")] = None,
    since: Since = None,
    limit: Limit = 10,
    allow_high_risk: AllowHighRisk = False,
) -> None:
    """Search job postings for hiring signals."""
    _signals(
        context,
        SourceType(source.value),
        keywords,
        since=since,
        limit=limit,
        location=location,
        allow_high_risk=allow_high_risk,
    )


@app.command()
def run(
    context: typer.Context,
    pipeline: Annotated[str, typer.Option(help=", ".join(PIPELINES))],
    input_file: Annotated[
        Path, typer.Option("--input", exists=True, dir_okay=False, help="CSV file.")
    ],
    concurrency: Annotated[int, typer.Option(min=1, max=50, help="Jobs at one time.")] = 5,
    fresh: Annotated[
        bool, typer.Option("--fresh", help="Repeat jobs that an earlier run finished.")
    ] = False,
    allow_high_risk: AllowHighRisk = False,
) -> None:
    """Run a pipeline over a CSV file. Interrupted runs continue where they stopped."""
    config = _config(context)
    try:
        build_jobs(pipeline, read_rows(input_file))  # fail before starting anything
    except InputError as exc:
        raise _fail(str(exc)) from None
    if pipeline in ("dealer_site_audit", "contact_discovery"):
        _require_contact(config)

    def progress(report: JobReport) -> None:
        typer.echo(f"{report.outcome.status.value}: {report.job.target}", err=True)

    reports = _run(
        config,
        lambda s: run_batch(
            s,
            pipeline,
            input_file,
            concurrency=concurrency,
            resume=not fresh,
            on_report=progress,
        ),
        allow_high_risk=allow_high_risk,
    )
    _emit(
        [
            {
                "target": r.job.target,
                "status": r.outcome.status.value,
                "reason": r.outcome.reason,
                "from_earlier_run": r.resumed,
                "job_id": r.job.id,
            }
            for r in reports
        ]
    )
    if any(r.outcome.status is not JobStatus.SUCCEEDED for r in reports):
        raise typer.Exit(1)


@app.command()
def channels(context: typer.Context, allow_high_risk: AllowHighRisk = False) -> None:
    """Show which platform actions can run now, and why others cannot."""
    config = _config(context)

    async def work(services: Services) -> list[Any]:
        if services.reach is None:
            return []
        return [c.model_dump(mode="json") for c in await services.reach.capabilities()]

    found = _run(config, work, allow_high_risk=allow_high_risk)
    _emit(found)
    if not any(item["available"] for item in found):
        raise typer.Exit(1)


class ExportFormat(StrEnum):
    JSONL = "jsonl"
    CSV = "csv"


@app.command()
def export(
    context: typer.Context,
    format_: Annotated[ExportFormat, typer.Option("--format", help="File format.")] = (
        ExportFormat.JSONL
    ),
    out: Annotated[Path, typer.Option(help="Folder to write into.")] = Path("out"),
    kind: Annotated[
        list[RecordKind] | None, typer.Option(help="Record kind; repeat for several.")
    ] = None,
) -> None:
    """Write stored records to files, one per record kind."""
    config = _config(context)

    async def work(services: Services) -> dict[str, Any]:
        written: dict[str, Any] = {}
        for item in kind or list(RecordKind):
            path = out / f"{item.value}.{format_.value}"
            writer = (
                services.storage.export_csv
                if format_ is ExportFormat.CSV
                else services.storage.export_jsonl
            )
            written[item.value] = {"path": str(path), "records": await writer(item, path)}
        return written

    _emit(_run(config, work))


@app.command()
def purge(context: typer.Context) -> None:
    """Delete records older than their retention period."""
    config = _config(context)
    config.settings.retention_days.purge_on_start = False  # so the counts are reported here
    _emit(_run(config, lambda s: s.storage.purge_expired(config.settings.retention_days)))


app.add_typer(leads_app, name="leads")
app.add_typer(crm_app, name="crm")
register_agent_commands(app)
register_watch_commands(app)


if __name__ == "__main__":
    app()
