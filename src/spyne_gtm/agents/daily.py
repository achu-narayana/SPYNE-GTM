"""The daily autopilot: one run that does a day's GTM work, then writes a digest.

Steps, each skippable:
1. find new dealers (web search; capped because search credits are free but limited)
2. audit new candidates' websites (Crawl4AI, Playwright fallback)
3. make leads of new companies and rescore every lead (rules)
4. rebuild dealer groups
5. watch lead websites for new posts
6. copy leads to the CRM
7. draft first emails for top tiers (one per dealer group)
8. draft due follow-ups
9. report and write the digest (Markdown file, plus the webhook if set)

Nothing is sent without approval unless autonomy was earned. Real websites are visited only
when the User-Agent carries a contact.
"""

import asyncio
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from spyne_gtm.agents.campaign import report, run_campaign
from spyne_gtm.agents.followups import run_followups
from spyne_gtm.agents.runtime import AgentRuntime
from spyne_gtm.core.log import get_logger
from spyne_gtm.crm.base import CrmCompany, GtmStage
from spyne_gtm.monitor.store import WatchStore
from spyne_gtm.sales.groups import GroupStore

log = get_logger(__name__)
CANDIDATE_CONFIDENCE = 0.2


async def sync_crm(rt: AgentRuntime) -> dict[str, Any]:
    synced, errors = 0, []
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
        except Exception as exc:  # demo mode refuses real domains; the CRM is a copy anyway
            errors.append(f"{row.domain}: {str(exc)[:100]}")
    return {"synced": synced, "skipped_or_failed": len(errors), "examples": errors[:3]}


async def _discover_and_audit(rt: AgentRuntime, *, discover: bool, audit: bool) -> dict[str, Any]:
    config = rt.gtm.config
    daily = rt.settings.daily
    out: dict[str, Any] = {}
    if not (discover and daily.discover_queries) and not (audit and daily.audit_new_limit):
        return out
    if not config.has_contact_in_user_agent:
        return {"skipped": "set a contact in the User-Agent to search and audit real websites"}
    # Imported here: these load the crawler and browser stack.
    from spyne_gtm.pipelines.dealer_discovery import discover as discover_dealers
    from spyne_gtm.pipelines.dealer_site_audit import audit_site
    from spyne_gtm.pipelines.runtime import build_services

    async with build_services(config) as services:
        if discover:
            found = []
            for query in daily.discover_queries:
                result = await discover_dealers(
                    services, query, limit=daily.discover_limit, max_queries=1
                )
                found += [c.domain for c in result.candidates if c.new]
                if result.status.value != "succeeded":
                    out["discover_stopped"] = result.reason
                    break
            out["discovered"] = found
        if audit and daily.audit_new_limit:
            audited: list[dict[str, str]] = []
            for lead in await rt.gtm.leads.all_leads():
                if len(audited) >= daily.audit_new_limit:
                    break
                company = await rt.gtm.storage.get_company(lead.domain)
                if company is None or company.photo_audit is not None:
                    continue
                if company.confidence > CANDIDATE_CONFIDENCE or lead.domain.endswith(".test"):
                    continue
                audited_site = await audit_site(services, f"https://{lead.domain}/")
                audited.append({"domain": lead.domain, "status": audited_site.status.value})
            out["audited"] = audited
    return out


async def run_daily(
    rt: AgentRuntime,
    *,
    discover: bool = True,
    audit: bool = True,
    watch: bool = True,
    campaign: bool = True,
    tiers: tuple[str, ...] | None = None,
    limit: int | None = None,
    followups: bool = True,
) -> dict[str, Any]:
    started = datetime.now(UTC)
    steps: dict[str, Any] = {}
    steps["research"] = await _discover_and_audit(rt, discover=discover, audit=audit)
    steps["new_leads"] = await rt.gtm.leads.adopt_companies()
    before = {row.domain: row.tier for row in await rt.gtm.leads.all_leads()}
    scores = await rt.gtm.leads.score_all(rt.gtm.rules)
    steps["tier_changes"] = {
        s.domain: f"{before.get(s.domain)} -> {s.tier}"
        for s in scores
        if before.get(s.domain) not in (None, s.tier)
    }
    companies = [
        c
        for row in await rt.gtm.leads.all_leads()
        if (c := await rt.gtm.storage.get_company(row.domain)) is not None
    ]
    steps["dealer_groups"] = await GroupStore(rt.gtm.database).rebuild(companies)
    if watch and rt.settings.daily.watch:
        steps["watch"] = await _watch(rt)
    steps["crm"] = await sync_crm(rt)
    if campaign:
        runs = await run_campaign(
            rt, tiers=tiers or tuple(rt.settings.daily.campaign_tiers), limit=limit
        )
        steps["campaign"] = {s: sum(r.status == s for r in runs) for s in {r.status for r in runs}}
    steps["followups"] = await run_followups(rt) if followups else []
    summary = await report(rt)
    steps["report"] = summary
    path = await write_digest(rt, started, steps)
    steps["digest"] = str(path)
    return steps


async def _watch(rt: AgentRuntime) -> dict[str, Any]:
    from spyne_gtm.monitor.fetch import PoliteFetcher
    from spyne_gtm.monitor.watch import Notifier, WatchService

    webhook = rt.gtm.config.secrets.alert_webhook_url
    fetcher = PoliteFetcher(rt.gtm.config, rt.gtm.guard, demo_web=os.environ.get("GTM_DEMO_WEB"))
    try:
        service = WatchService(
            rt.gtm, fetcher, notifier=Notifier(webhook.get_secret_value() if webhook else None)
        )
        results = await service.run()
    finally:
        await fetcher.aclose()
    return {
        "sites": len(results),
        "new_posts": sum(len(r.new_posts) for r in results),
        "refused": sum(r.status == "refused" for r in results),
    }


async def write_digest(rt: AgentRuntime, started: datetime, steps: dict[str, Any]) -> Path:
    summary = steps["report"]
    waiting = await rt.outreach.drafts(status="awaiting_approval")
    alerts = await WatchStore(rt.gtm.database).alerts(unread=True, limit=20)
    lines = [
        f"# GTM digest, {started:%Y-%m-%d}",
        "",
        "Synthetic demo data unless a lead's domain is real. Nothing was sent to real dealers.",
        "",
        "## Today",
        f"- New leads: {steps['new_leads']}",
        f"- Tier changes: {len(steps['tier_changes'])}"
        + (
            f" ({', '.join(f'{d} {c}' for d, c in steps['tier_changes'].items())})"
            if steps["tier_changes"]
            else ""
        ),
        f"- Dealer groups: {steps['dealer_groups']}",
        f"- Website posts found: {steps.get('watch', {}).get('new_posts', 'not checked')}",
        f"- First emails: {steps.get('campaign', {})}",
        f"- Follow-ups drafted: {len(steps['followups'])}",
        f"- Research: {steps['research'] or 'nothing to do'}",
        "",
        f"## Waiting for you ({len(waiting)})",
        *[f"- Draft {d.id}: {d.domain} ({d.kind}) - {d.content.subject}" for d in waiting[:20]],
        "",
        f"## Unread alerts ({len(alerts)})",
        *[f"- {a.domain}: {a.title}" for a in alerts],
        "",
        "## Pipeline",
        f"- Leads by stage: {summary['leads_by_stage']}",
        f"- Replies: {summary['replies_by_label']}",
        f"- Emails written: {summary['emails_written']}; gate refusals: {summary['gate_refusals']}",
        f"- Auto-send level: {summary['autonomy']['level']}"
        f" (missing: {'; '.join(summary['autonomy']['missing']) or 'nothing'})",
        f"- CRM: {summary['crm']}, errors this run: {summary['crm_errors_this_run']}",
    ]
    text = "\n".join(lines) + "\n"
    folder = rt.settings.daily.digest_dir
    path = folder / f"{started:%Y-%m-%d}.md"
    await asyncio.to_thread(folder.mkdir, parents=True, exist_ok=True)
    await asyncio.to_thread(path.write_text, text, "utf-8")
    webhook = rt.gtm.config.secrets.alert_webhook_url
    if webhook is not None:
        from spyne_gtm.monitor.watch import Notifier

        await Notifier(webhook.get_secret_value()).send(
            f"GTM digest {started:%Y-%m-%d}: {len(waiting)} drafts waiting, "
            f"{len(alerts)} unread alerts, {steps['new_leads']} new leads."
        )
    return path
