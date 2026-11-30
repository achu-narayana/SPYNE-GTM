"""Commands for the website watch and the knowledge graph."""

import os
import time
import webbrowser
from dataclasses import asdict
from pathlib import Path
from typing import Annotated, Any

import typer

from spyne_gtm.cli_gtm import _config, emit, run_gtm

watch_app = typer.Typer(no_args_is_help=True, help="Watch lead websites for new posts.")
graph_app = typer.Typer(no_args_is_help=True, help="Interactive knowledge graph of the leads.")
LocalCrm = Annotated[bool, typer.Option("--local-crm", help="Use the CRM table in the database.")]
DEFAULT_GRAPH = Path("data/graph/leads.html")


def _watch_once(context: typer.Context, domains: list[str] | None, local_crm: bool) -> list[Any]:
    from spyne_gtm.monitor.fetch import PoliteFetcher
    from spyne_gtm.monitor.watch import Notifier, WatchService

    config = _config(context)
    webhook = config.secrets.alert_webhook_url

    async def work(s: Any) -> list[dict[str, Any]]:
        fetcher = PoliteFetcher(config, s.guard, demo_web=os.environ.get("GTM_DEMO_WEB"))
        try:
            service = WatchService(
                s, fetcher, notifier=Notifier(webhook.get_secret_value() if webhook else None)
            )
            return [asdict(r) for r in await service.run(domains)]
        finally:
            await fetcher.aclose()

    results: list[Any] = run_gtm(config, work, local_crm=local_crm)
    return results


def _summary(results: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "sites": len(results),
        "by_status": {
            s: sum(r["status"] == s for r in results)
            for s in sorted({r["status"] for r in results})
        },
        "new_posts": [{"domain": r["domain"], **p} for r in results for p in r["new_posts"]],
        "tier_changes": {r["domain"]: r["tier_change"] for r in results if r["tier_change"]},
        "refused": {r["domain"]: r["detail"] for r in results if r["status"] == "refused"},
    }


@watch_app.command("run")
def watch_run(
    context: typer.Context,
    domain: Annotated[list[str] | None, typer.Option(help="Only these domains.")] = None,
    local_crm: LocalCrm = False,
) -> None:
    """Check every active lead's site once. The first check of a site records its posts silently."""
    emit(_summary(_watch_once(context, domain, local_crm)))


@watch_app.command("loop")
def watch_loop(
    context: typer.Context,
    interval: Annotated[int, typer.Option(min=300, help="Seconds between rounds.")] = 3600,
    rounds: Annotated[int | None, typer.Option(min=1, help="Stop after this many rounds.")] = None,
    graph: Annotated[Path | None, typer.Option(help="Rebuild this graph file each round.")] = None,
    local_crm: LocalCrm = False,
) -> None:
    """Keep watching. Each round prints its summary and, if asked, rebuilds the graph."""
    done = 0
    while rounds is None or done < rounds:
        emit({"round": done + 1, **_summary(_watch_once(context, None, local_crm))})
        if graph is not None:
            graph_build(context, out=graph, open_browser=False)
        done += 1
        if rounds is None or done < rounds:
            time.sleep(interval)


@watch_app.command("alerts")
def watch_alerts(
    context: typer.Context,
    unread: Annotated[bool, typer.Option(help="Only unread alerts.")] = False,
    mark_read: Annotated[bool, typer.Option(help="Mark all alerts as read afterwards.")] = False,
) -> None:
    from spyne_gtm.monitor.store import WatchStore

    config = _config(context)

    async def work(s: Any) -> dict[str, Any]:
        store = WatchStore(s.database)
        rows = await store.alerts(unread=unread)
        marked = await store.mark_read() if mark_read else 0
        return {
            "alerts": [
                {
                    "id": a.id,
                    "domain": a.domain,
                    "kind": a.kind,
                    "title": a.title,
                    "detail": a.detail,
                    "read": a.read,
                }
                for a in rows
            ],
            "marked_read": marked,
        }

    emit(run_gtm(config, work, local_crm=True))


@graph_app.command("build")
def graph_build(
    context: typer.Context,
    out: Annotated[Path, typer.Option(help="Where to write the HTML page.")] = DEFAULT_GRAPH,
    open_browser: Annotated[bool, typer.Option("--open", help="Open it in the browser.")] = False,
) -> None:
    """Write the interactive graph: companies, tiers, stages, platforms, signals and posts."""
    from spyne_gtm.monitor.graph import build_graph, write_graph

    config = _config(context)
    graph = run_gtm(config, build_graph, local_crm=True)
    path = write_graph(graph, out if out.is_absolute() else Path.cwd() / out)
    emit({"file": str(path), **graph["stats"]})
    if open_browser:
        webbrowser.open(path.resolve().as_uri())


def register(app: typer.Typer) -> None:
    app.add_typer(watch_app, name="watch")
    app.add_typer(graph_app, name="graph")
