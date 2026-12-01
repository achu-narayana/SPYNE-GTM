"""Runs the graphs: campaigns, approvals, inbox processing and the report."""

import asyncio
import email
import email.policy
import json
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from email.message import EmailMessage
from email.utils import parseaddr
from pathlib import Path
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.types import Command
from sqlalchemy.exc import IntegrityError

from spyne_gtm.agents.graph import Decision, build_outbound_graph, build_reply_graph, thread_id
from spyne_gtm.agents.replies import (
    Classification,
    classify_reply,
    prepare_reply_text,
    reply_draft,
)
from spyne_gtm.agents.runtime import AgentRuntime
from spyne_gtm.core.log import get_logger
from spyne_gtm.core.models import utcnow
from spyne_gtm.core.urls import normalize_domain
from spyne_gtm.crm.base import DEAL_STAGE_FOR, CrmCompany, GtmStage
from spyne_gtm.outreach.mailbox import intended_domain
from spyne_gtm.outreach.store import ReplyRow
from spyne_gtm.sales.groups import GroupStore

log = get_logger(__name__)


@dataclass(frozen=True)
class LeadRun:
    domain: str
    status: str
    draft_id: int | None
    detail: str = ""


def _config(rt: AgentRuntime, thread: str) -> RunnableConfig:
    config: RunnableConfig = {**rt.run_config, "configurable": {"thread_id": thread}}
    return config


def _outcome(domain: str, result: dict[str, Any]) -> LeadRun:
    status = "awaiting_approval" if result.get("__interrupt__") else result.get("status", "?")
    return LeadRun(domain, status, result.get("draft_id"), result.get("detail", ""))


async def run_campaign(
    rt: AgentRuntime,
    *,
    tiers: tuple[str, ...] = ("A", "B"),
    limit: int | None = None,
    domains: tuple[str, ...] = (),
    preview: bool = False,
) -> list[LeadRun]:
    """Draft (and, where allowed, send) a first email for each scored lead in the tiers.

    With `domains`, only those dealers are drafted, whatever their tier.
    """
    graph = build_outbound_graph(rt)
    limit = limit or rt.settings.budget.leads_per_run
    results: list[LeadRun] = []
    scored = await rt.gtm.leads.all_leads(stage=GtmStage.SCORED)
    if domains:
        ready = {lead.domain for lead in scored}
        for domain in domains:
            if domain not in ready:
                lead = await rt.gtm.leads.get(domain)
                stage = lead.stage.replace("_", " ") if lead else "unknown"
                results.append(
                    LeadRun(domain, "skipped", None, f"not ready for a first email ({stage})")
                )
        scored = [lead for lead in scored if lead.domain in domains]
    for lead in scored:
        if len(results) >= limit:
            break
        if not domains and lead.tier not in tiers:
            continue
        if (sibling := await _group_contacted(rt, lead.domain)) is not None:
            results.append(
                LeadRun(
                    lead.domain, "skipped", None, f"dealer group already contacted via {sibling}"
                )
            )
            continue
        if await rt.gate.killed():
            results.append(LeadRun(lead.domain, "stopped", None, "kill switch on"))
            break
        config = _config(rt, thread_id(lead.domain))
        snapshot = await graph.aget_state(config)
        if snapshot.next:
            results.append(LeadRun(lead.domain, "awaiting_approval", None, "already waiting"))
            continue
        result = await graph.ainvoke(
            {"domain": lead.domain, "step": 1, "kind": "outbound", "preview": preview}, config
        )
        results.append(_outcome(lead.domain, result))
        if (
            rt.router is not None
            and rt.router.max_calls is not None
            and (rt.router.calls >= rt.router.max_calls)
        ):
            log.warning("campaign.budget_reached", calls=rt.router.calls)
            results.append(LeadRun("-", "stopped", None, "model call budget for this run reached"))
            break
    await rt.autonomy.enforce()
    return results


async def _group_contacted(rt: AgentRuntime, domain: str) -> str | None:
    """Another showroom of the same dealer group that is already being contacted."""
    untouched = {GtmStage.NEW.value, GtmStage.SCORED.value, GtmStage.DISQUALIFIED.value}
    for sibling in await GroupStore(rt.gtm.database).siblings(domain):
        lead = await rt.gtm.leads.get(sibling)
        if lead is not None and lead.stage not in untouched:
            return sibling
    return None


async def book_meeting(
    rt: AgentRuntime, domain: str, when: datetime, note: str = ""
) -> dict[str, Any]:
    """Record a booked demo: lead stage, CRM deal (demo booked), a task at the time, a note."""
    lead = await rt.gtm.leads.get(domain)
    company = await rt.gtm.storage.get_company(domain)
    if lead is None or company is None:
        raise LookupError(f"no lead {domain}")
    await rt.gtm.leads.set_stage(domain, GtmStage.MEETING)
    synced = True
    try:
        await rt.gtm.crm.upsert_company(
            CrmCompany(
                domain=domain,
                name=company.name[:200],
                stage=GtmStage.MEETING,
                icp_score=lead.score,
                icp_tier=lead.tier,
            )
        )
        await rt.gtm.crm.upsert_deal(
            domain, f"{company.name[:80]} - photo upgrade", DEAL_STAGE_FOR[GtmStage.MEETING]
        )
        await rt.gtm.crm.create_task(domain, f"Demo with {company.name[:80]}", when)
        await rt.gtm.crm.add_note(domain, "Demo booked", f"Synthetic demo. {note}".strip())
    except Exception as exc:  # the CRM is a copy; the lead stage is already saved
        rt.crm_errors += 1
        synced = False
        log.warning("crm.meeting_sync_failed", domain=domain, error=str(exc)[:200])
    return {
        "domain": domain,
        "stage": GtmStage.MEETING.value,
        "when": when.isoformat(),
        "crm_synced": synced,
    }


async def decide(rt: AgentRuntime, draft_id: int, decision: Decision) -> LeadRun:
    """Resume the waiting graph for a draft with a person's decision."""
    row = await rt.outreach.draft(draft_id)
    if row is None:
        raise LookupError(f"no draft {draft_id}")
    if row.status != "awaiting_approval":
        raise LookupError(f"draft {draft_id} is {row.status}, not awaiting approval")
    graph = build_outbound_graph(rt) if row.kind == "outbound" else build_reply_graph(rt)
    config = _config(rt, thread_id(row.domain, row.step, row.kind))
    snapshot = await graph.aget_state(config)
    if "approval" not in snapshot.next:
        raise LookupError(f"draft {draft_id} has no waiting approval step")
    result = await graph.ainvoke(Command(resume=dict(decision)), config)
    return _outcome(row.domain, result)


# -- inbox ----------------------------------------------------------------------


def read_eml(path: Path) -> EmailMessage:
    with path.open("rb") as handle:
        message = email.message_from_binary_file(handle, policy=email.policy.default)
    if not isinstance(message, EmailMessage):
        raise ValueError(f"{path.name} is not an email")
    return message


def _body(message: EmailMessage) -> str:
    part = message.get_body(preferencelist=("plain",))
    return part.get_content() if part is not None else ""


async def ingest_inbox(
    rt: AgentRuntime, folder: Path, *, synthetic: bool = True
) -> list[dict[str, Any]]:
    """Classify each new reply, update lead, suppression and CRM, and start reply drafts."""
    results = []
    reply_graph = build_reply_graph(rt)
    paths = await asyncio.to_thread(lambda: sorted(folder.glob("*.eml")))
    for path in paths:
        message = read_eml(path)
        message_id = str(message.get("Message-ID", path.name))
        sender = parseaddr(str(message.get("From", "")))[1].lower()
        subject = str(message.get("Subject", ""))
        in_reply_to = str(message.get("In-Reply-To", "")).strip() or None
        sent = await rt.outreach.outbox_by_message_id(in_reply_to) if in_reply_to else None
        domain = sent.domain if sent else None
        tagged = intended_domain(subject) if domain is None else None
        if tagged is not None and await rt.gtm.leads.get(tagged):
            domain = tagged
            sent = await _first_outbox(rt, tagged)
        if domain is None and "@" in sender:
            try:
                candidate = normalize_domain(sender.rpartition("@")[2])
            except ValueError:
                candidate = None
            if candidate and await rt.gtm.leads.get(candidate):
                domain = candidate
        text = prepare_reply_text(_body(message), rt.gtm.guard)
        label = await classify_reply(rt.router, sender, subject, text)
        try:
            async with rt.outreach.db.write() as session:
                session.add(
                    ReplyRow(
                        message_id=message_id,
                        domain=domain,
                        in_reply_to=in_reply_to,
                        label=label.label,
                        decided_by=label.decided_by,
                        confidence=label.confidence,
                        text=text,
                        flags_json=json.dumps(label.flags),
                        received_at=utcnow().timestamp(),
                        synthetic=synthetic,
                    )
                )
        except IntegrityError:
            continue  # already processed
        action = await _act(
            rt, reply_graph, domain, sender, label, sent.message_id if sent else None
        )
        results.append(
            {
                "file": path.name,
                "domain": domain,
                "label": label.label,
                "decided_by": label.decided_by,
                "action": action,
                "flags": label.flags,
            }
        )
    await rt.autonomy.enforce()
    return results


async def _first_outbox(rt: AgentRuntime, domain: str) -> Any:
    rows = [r for r in await rt.outreach.outbox() if r.domain == domain]
    return rows[0] if rows else None


async def _act(
    rt: AgentRuntime,
    reply_graph: Any,
    domain: str | None,
    sender: str,
    label: Classification,
    original_message_id: str | None,
) -> str:
    if domain is None:
        return "unmatched: left for a person"
    stage_for = {
        "interested": GtmStage.INTERESTED,
        "question": GtmStage.REPLIED,
        "not_now": GtmStage.REPLIED,
        "not_interested": GtmStage.NOT_INTERESTED,
        "unsubscribe": GtmStage.UNSUBSCRIBED,
        "bounce": GtmStage.BOUNCED,
    }
    action = "none"
    if label.label == "unsubscribe":
        await rt.outreach.suppress(domain, "unsubscribe")
        action = "suppressed company"
    elif label.label == "bounce":
        address = await rt.gtm.storage.get_company(domain)
        if address and address.emails:
            await rt.outreach.suppress(address.emails[0], "bounce")
        action = "suppressed address"
    lead = await rt.gtm.leads.get(domain)
    final = {GtmStage.UNSUBSCRIBED.value, GtmStage.BOUNCED.value}
    if (stage := stage_for.get(label.label)) is not None and (
        lead is None or lead.stage not in final or stage.value in final
    ):
        await rt.gtm.leads.set_stage(domain, stage)
    if lead is not None and lead.stage in final and label.label not in {"unsubscribe", "bounce"}:
        return f"{action}; lead already {lead.stage}, no reply drafted"
    await _crm_after_reply(rt, domain, label)
    draft = reply_draft(label.label, rt.settings.sender.name, rt.settings.booking_url)
    if draft is not None:
        step = 2 + len(
            [d for d in await rt.outreach.drafts() if d.domain == domain and d.kind == "reply"]
        )
        config = _config(rt, thread_id(domain, step, "reply"))
        await reply_graph.ainvoke(
            {
                "domain": domain,
                "step": step,
                "kind": "reply",
                "in_reply_to": original_message_id,
                "draft": draft.model_dump(),
                "writer": "reply-template",
            },
            config,
        )
        action = "reply drafted for approval" if action == "none" else f"{action}; reply drafted"
    return action


async def _crm_after_reply(rt: AgentRuntime, domain: str, label: Classification) -> None:
    lead = await rt.gtm.leads.get(domain)
    company = await rt.gtm.storage.get_company(domain)
    if lead is None or company is None:
        return
    try:
        stage = GtmStage(lead.stage)
        await rt.gtm.crm.upsert_company(
            CrmCompany(
                domain=domain,
                name=company.name[:200],
                stage=stage,
                icp_score=lead.score,
                icp_tier=lead.tier,
            )
        )
        if (deal := DEAL_STAGE_FOR.get(stage)) is not None:
            await rt.gtm.crm.upsert_deal(domain, f"{company.name[:80]} - photo upgrade", deal)
        await rt.gtm.crm.add_note(
            domain,
            f"Reply classified: {label.label}",
            f"Synthetic demo reply. Decided by {label.decided_by}.",
        )
        if label.label in {"interested", "question"}:
            from datetime import timedelta

            await rt.gtm.crm.create_task(
                domain,
                "Answer the reply (draft waiting for approval)",
                utcnow() + timedelta(days=1),
            )
    except Exception as exc:
        rt.crm_errors += 1
        log.warning("crm.reply_sync_failed", domain=domain, error=str(exc)[:200])


# -- report -------------------------------------------------------------------


async def report(rt: AgentRuntime) -> dict[str, Any]:
    leads = await rt.gtm.leads.all_leads()
    drafts = await rt.outreach.drafts()
    replies = []
    async with rt.outreach.db.read() as session:
        from sqlalchemy import select

        replies = list((await session.execute(select(ReplyRow))).scalars())
    gate = await rt.outreach.gate_log()
    status = await rt.autonomy.status()
    usage = []
    if rt.router is not None:
        from spyne_gtm.llm.quota import QuotaTracker

        usage = [u.__dict__ for u in await QuotaTracker(rt.gtm.database).usage_last_day()]
    return {
        "leads_by_stage": dict(Counter(lead.stage for lead in leads)),
        "leads_by_tier": dict(sorted(Counter(lead.tier or "-" for lead in leads).items())),
        "drafts_by_status": dict(Counter(d.status for d in drafts)),
        "drafts_by_writer": dict(Counter(d.writer for d in drafts)),
        "emails_written": len(await rt.outreach.outbox()),
        "replies_by_label": dict(Counter(r.label for r in replies)),
        "gate_refusals": dict(Counter(g.check for g in gate if not g.allowed)),
        "suppressed": len(await rt.outreach.suppressions()),
        "autonomy": {
            "level": status.level,
            "eligible": status.eligible,
            "missing": status.reasons,
            "stats": status.stats,
        },
        "kill_switch": await rt.gate.killed(),
        "model_mode": rt.model_mode,
        "model_usage_24h": usage,
        "crm": rt.gtm.crm.name,
        "crm_errors_this_run": rt.crm_errors,
        "tracing": rt.tracer.enabled,
    }
