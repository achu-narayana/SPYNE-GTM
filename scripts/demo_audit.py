"""Audit three dealer sites and print each company with its photo audit and tech stack.

    python scripts/demo_audit.py                  three invented sites on this machine
    python scripts/demo_audit.py URL URL URL      real websites

Real websites need a contact in the configured User-Agent. Nothing from the demo
sites is stored: the local run uses a temporary database.
"""

import argparse
import asyncio
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from demo_sites import DEALERS, serve_dealers
from spyne_gtm.core.config import AppConfig, load_config
from spyne_gtm.core.log import configure_logging
from spyne_gtm.core.models import JobStatus
from spyne_gtm.core.robots import RobotsResponse
from spyne_gtm.pipelines.dealer_site_audit import AuditResult, audit_site
from spyne_gtm.pipelines.runtime import Overrides, build_services

CONFIG_DIR = Path(__file__).resolve().parents[1] / "config"


async def _resolve_locally(_host: str) -> list[str]:
    return ["93.184.216.34"]  # a public address; the browser is pointed at this machine


async def _local_robots(url: str, user_agent: str) -> RobotsResponse:
    parts = urlsplit(url)
    async with httpx.AsyncClient() as client:
        response = await client.get(
            f"http://127.0.0.1:{parts.port}{parts.path}",
            headers={"User-Agent": user_agent, "Host": parts.netloc},
        )
    return RobotsResponse(response.status_code, response.text)


async def audit_all(
    config: AppConfig, urls: Sequence[str], overrides: Overrides | None = None
) -> list[AuditResult]:
    async with build_services(config, overrides=overrides) as services:
        return [await audit_site(services, url) for url in urls]


def _print(result: AuditResult) -> None:
    print(f"\n=== {result.url}: {result.status.value} {result.reason}".rstrip())
    if result.company is None:
        return
    shown = result.company.model_dump_json(indent=2, exclude={"sources"})
    print(shown)
    print(f"sources: {len(result.company.sources)} pages")
    print(f"inventory count method: {result.inventory_method}")
    print(f"people: {[f'{p.name} ({p.title})' for p in result.contacts]}")
    print(f"signals: {[f'{s.type.value}: {s.text}' for s in result.signals]}")
    for note in result.notes:
        print(f"note: {note}")


def local_overrides() -> Overrides:
    """Send every host name to this machine, where the demo sites are served."""
    return Overrides(
        resolver=_resolve_locally,
        robots_fetcher=_local_robots,
        browser_args=["--host-resolver-rules=MAP * 127.0.0.1"],
    )


def run_local() -> list[AuditResult]:
    config = load_config(CONFIG_DIR)
    # Nothing leaves this machine, so the politeness delays are shortened.
    policy = config.rate_limits.default
    policy.requests_per_minute, policy.burst, policy.jitter_seconds = 600, 10, (0.0, 0.0)
    config.settings.llm.enabled = False
    with tempfile.TemporaryDirectory() as folder, serve_dealers() as port:
        config.settings.database_url = f"sqlite+aiosqlite:///{Path(folder, 'demo.db').as_posix()}"
        urls = [f"http://{dealer.host}:{port}/" for dealer in DEALERS]
        return asyncio.run(audit_all(config, urls, local_overrides()))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("urls", nargs="*", help="dealer websites; none runs the local demo")
    urls = parser.parse_args().urls
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    configure_logging("WARNING", json_output=False)
    if urls:
        config = load_config(CONFIG_DIR)
        if not config.has_contact_in_user_agent:
            print("Set a contact in user_agent (config/settings.yaml) first.", file=sys.stderr)
            return 2
        results = asyncio.run(audit_all(config, urls))
    else:
        print("Local demo: the three sites below are invented.")
        results = run_local()
    for result in results:
        _print(result)
    return 0 if all(r.status is JobStatus.SUCCEEDED for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
