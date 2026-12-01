"""Watches each lead's website for new posts and tells you about them.

On a site's first check, existing posts are recorded silently (the baseline). After that,
each new post:
- is checked for buying signals with the scraper's keyword rules
- is saved as a ``Signal`` when one matches, and the lead is rescored
- raises an alert, plus a second alert when the ICP tier changes

Alerts are delivered as a CRM note (with a task for strong signals), to an optional webhook,
and on the knowledge graph. Post text is untrusted: it is cleaned and flagged, and it cannot
change a score except through the same keyword rules used everywhere else.
"""

import asyncio
import json
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import httpx

from spyne_gtm.core.http import tls
from spyne_gtm.core.log import get_logger
from spyne_gtm.core.models import Provenance, Signal, SignalType, SourceType, utcnow
from spyne_gtm.crm.base import CrmAdapter, CrmCompany, GtmStage
from spyne_gtm.extractors.signals import find_matches, signal_terms
from spyne_gtm.monitor.fetch import Page, PoliteFetcher, Refused
from spyne_gtm.monitor.posts import FEED_PATHS, Post, discover_sources, parse_feed, parse_listing
from spyne_gtm.monitor.store import PostRow, WatchStateRow, WatchStore
from spyne_gtm.sales.sanitize import injection_flags
from spyne_gtm.sales.services import GtmServices

log = get_logger(__name__)
REDISCOVER_AFTER = timedelta(days=7).total_seconds()
STRONG = {SignalType.HIRING, SignalType.EXPANSION, SignalType.FUNDING}
COLLECTOR = "watch"


@dataclass
class SiteResult:
    domain: str
    status: str
    new_posts: list[dict[str, Any]] = field(default_factory=list)
    tier_change: str | None = None
    detail: str = ""


class Notifier:
    """Optional webhook (Slack, Discord or Teams incoming webhooks accept {"text": ...})."""

    def __init__(
        self, url: str | None, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self.url = url
        self._transport = transport

    async def send(self, text: str) -> bool:
        if not self.url:
            return False
        try:
            async with httpx.AsyncClient(
                timeout=10, transport=self._transport, verify=tls()
            ) as client:
                response = await client.post(self.url, json={"text": text[:1500]})
            return response.is_success
        except httpx.HTTPError as exc:
            log.warning("watch.webhook_failed", error=type(exc).__name__)
            return False


class WatchService:
    def __init__(
        self,
        gtm: GtmServices,
        fetcher: PoliteFetcher,
        *,
        notifier: Notifier | None = None,
    ) -> None:
        self.gtm = gtm
        self.fetcher = fetcher
        self.store = WatchStore(gtm.database)
        self.notifier = notifier or Notifier(None)
        self.terms = signal_terms(gtm.config.icp)

    async def run(
        self, domains: list[str] | None = None, *, concurrency: int = 6
    ) -> list[SiteResult]:
        """Check sites in parallel. The fetcher still spaces requests to any one site."""
        wanted = [
            lead.domain
            for lead in await self.gtm.leads.all_leads()
            if (not domains or lead.domain in domains)
            and lead.stage not in {GtmStage.DISQUALIFIED, GtmStage.UNSUBSCRIBED}
        ]
        gate = asyncio.Semaphore(concurrency)

        async def one(domain: str) -> SiteResult:
            async with gate:
                try:
                    return await self.check(domain)
                except Exception as exc:  # one broken site must not stop the round
                    log.warning("watch.site_failed", domain=domain, error=str(exc)[:200])
                    return SiteResult(domain, "error", detail=type(exc).__name__)

        return list(await asyncio.gather(*(one(d) for d in wanted)))

    async def _sources(self, domain: str, state: WatchStateRow) -> list[tuple[str, str]] | str:
        now = utcnow().timestamp()
        if state.sources_json != "[]" and now - state.discovered_at < REDISCOVER_AFTER:
            return [(str(k), str(u)) for k, u in json.loads(state.sources_json)]
        home = f"https://{domain}/"
        page = await self.fetcher.get(home)
        if isinstance(page, Refused):
            return page.reason
        sources = discover_sources(page.text, page.url, domain) if page.status == 200 else []
        if not sources:
            # No link on the home page: try the usual feed address once.
            for path in FEED_PATHS[:1]:
                sources.append(("feed", f"https://{domain}{path}"))
        state.sources_json = json.dumps(sources)
        state.discovered_at = now
        return sources

    async def _read(
        self, domain: str, sources: list[tuple[str, str]]
    ) -> tuple[list[Post], list[str]]:
        posts: dict[str, Post] = {}
        problems = []
        for kind, url in sources:
            page = await self.fetcher.get(url)
            if isinstance(page, Refused):
                problems.append(f"{url}: {page.reason}")
                continue
            if page.status != 200:
                problems.append(f"{url}: HTTP {page.status}")
                continue
            found = self._parse(kind, page, domain)
            for post in found:
                posts.setdefault(post.id, post)
        return list(posts.values()), problems

    @staticmethod
    def _parse(kind: str, page: Page, domain: str) -> list[Post]:
        looks_xml = "xml" in page.content_type or page.text.lstrip().startswith("<?xml")
        if kind == "feed" or looks_xml:
            return parse_feed(page.text, page.url, domain)
        return parse_listing(page.text, page.url, domain)

    async def check(self, domain: str) -> SiteResult:
        state = await self.store.state(domain) or WatchStateRow(
            domain=domain,
            sources_json="[]",
            discovered_at=0.0,
            last_checked=0.0,
            status="new",
            detail="",
        )
        first_check = state.last_checked == 0
        sources = await self._sources(domain, state)
        if isinstance(sources, str):
            state.status, state.detail = "refused", sources
            await self.store.save_state(state)
            return SiteResult(domain, "refused", detail=sources)
        posts, problems = await self._read(domain, sources)
        known = await self.store.known_post_ids(domain)
        new = [p for p in posts if p.id not in known]
        result = SiteResult(
            domain, "baseline" if first_check else "checked", detail="; ".join(problems)
        )
        tier_before = (await self.gtm.leads.get(domain) or _NoLead).tier
        for post in new:
            matches = [] if first_check else find_matches(post.title, post.summary, self.terms)
            flags = injection_flags(f"{post.title}\n{post.summary}")
            await self.store.add_post(
                PostRow(
                    id=post.id,
                    domain=domain,
                    url=post.url,
                    title=post.title,
                    summary=post.summary,
                    published_at=post.published_at.timestamp() if post.published_at else None,
                    first_seen=utcnow().timestamp(),
                    baseline=first_check,
                    signals_json=json.dumps([m.type.value for m in matches]),
                    flags_json=json.dumps(flags),
                )
            )
            if first_check:
                continue
            for match in matches:
                await self.gtm.storage.save_signal(
                    Signal(
                        company_domain=domain,
                        type=match.type,
                        text=match.snippet or post.title,
                        url=post.url,
                        source=SourceType.WEB,
                        published_at=post.published_at,
                        strength=0.7 if match.type in STRONG else 0.4,
                        confidence=0.7,
                        provenance=Provenance(source_url=post.url, collector=COLLECTOR),
                    )
                )
            result.new_posts.append(
                {
                    "title": post.title,
                    "url": post.url,
                    "signals": [m.type.value for m in matches],
                    "flags": flags,
                }
            )
            await self._alert_post(domain, post, [m.type for m in matches], flags)
        if result.new_posts and any(p["signals"] for p in result.new_posts):
            await self.gtm.leads.score_all(self.gtm.rules)  # cheap: rules only
            tier_after = (await self.gtm.leads.get(domain) or _NoLead).tier
            if tier_after != tier_before:
                result.tier_change = f"{tier_before} -> {tier_after}"
                await self._alert(
                    domain,
                    "tier_change",
                    f"ICP tier {result.tier_change}",
                    "New signals from the website changed the rules-based score.",
                )
        state.last_checked = utcnow().timestamp()
        state.status = result.status
        state.detail = result.detail
        await self.store.save_state(state)
        return result

    async def _alert_post(
        self, domain: str, post: Post, signals: list[SignalType], flags: list[str]
    ) -> None:
        kinds = ", ".join(s.value for s in signals) or "no buying signal"
        detail = f"{post.url}\nSignals: {kinds}"
        if flags:
            detail += "\nFlagged: the post text looks like it is addressing an AI."
        await self._alert(
            domain,
            "new_post",
            f"New post: {post.title}",
            detail,
            post.id,
            task=any(s in STRONG for s in signals),
        )

    async def _alert(
        self,
        domain: str,
        kind: str,
        title: str,
        detail: str,
        post_id: str | None = None,
        *,
        task: bool = False,
    ) -> None:
        alert = await self.store.add_alert(domain, kind, title, detail, post_id)
        delivered = ["graph"]
        if await _crm_note(self.gtm.crm, self.gtm, domain, title, detail, task=task):
            delivered.append(f"crm:{self.gtm.crm.name}")
        if await self.notifier.send(f"[{domain}] {title}\n{detail}"):
            delivered.append("webhook")
        await self.store.mark_delivered(alert.id, delivered)
        log.info("watch.alert", domain=domain, kind=kind, delivered=delivered)


class _NoLead:
    tier: str | None = None


async def _crm_note(
    crm: CrmAdapter, gtm: GtmServices, domain: str, title: str, detail: str, *, task: bool
) -> bool:
    lead = await gtm.leads.get(domain)
    company = await gtm.storage.get_company(domain)
    if lead is None or company is None:
        return False
    try:
        await crm.upsert_company(
            CrmCompany(
                domain=domain,
                name=company.name[:200],
                stage=GtmStage(lead.stage),
                icp_score=lead.score,
                icp_tier=lead.tier,
            )
        )
        await crm.add_note(domain, title[:200], f"Website watch (synthetic demo). {detail}")
        if task:
            await crm.create_task(
                domain, f"Follow up on: {title[:150]}", utcnow() + timedelta(days=2)
            )
    except Exception as exc:  # the CRM is a copy; an outage must not stop the watch
        log.warning("watch.crm_failed", domain=domain, error=str(exc)[:200])
        return False
    return True
