"""The LangGraph flows.

Outbound, one thread per lead:
    research -> write -> ground -> critic -> save -> (auto or approval) -> send -> crm
A failed fact check or a critic "revise" loops back to the writer once. Routing between steps
is plain code (conditional edges), so text from websites or models cannot change the path.

Reply, one thread per reply that needs an answer:
    save -> approval -> send -> crm      (never automatic)

``interrupt()`` re-runs its node on resume, so the approval node does nothing before the
interrupt, and sending is a separate node. State holds only ids and plain values.
"""

from typing import Any, Literal, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import interrupt

from spyne_gtm.agents.critic import critique
from spyne_gtm.agents.runtime import AgentRuntime
from spyne_gtm.agents.writer import TEMPLATE_WRITER, WriterInput, template_draft, write_draft
from spyne_gtm.core.log import get_logger
from spyne_gtm.crm.base import DEAL_STAGE_FOR, CrmCompany, GtmStage
from spyne_gtm.memory.store import select_claims
from spyne_gtm.outreach.experiments import SubjectExperiment
from spyne_gtm.outreach.grounding import check_grounding
from spyne_gtm.outreach.models import DraftContent
from spyne_gtm.sales.personas import pick_persona

log = get_logger(__name__)
MAX_REVISIONS = 1


class Decision(TypedDict, total=False):
    decision: Literal["approved", "edited", "rejected"]
    by: str
    reason: str
    factual: bool
    #: For "edited": the new subject and sentences.
    content: dict[str, Any]


class OutboundState(TypedDict, total=False):
    domain: str
    step: int
    kind: Literal["outbound", "reply"]
    in_reply_to: str | None
    tier: str
    status: str
    draft: dict[str, Any]
    writer: str
    problems: list[str]
    critic: dict[str, Any]
    revisions: int
    draft_id: int
    sent_path: str
    detail: str
    #: A preview for a person to read (scripts/prepare_emails.py): poor-fit (tier D) dealers
    #: get one too. It still needs approval and passes the same checks.
    preview: bool


def thread_id(domain: str, step: int = 1, kind: str = "outbound") -> str:
    return f"{kind}:{domain}:{step}"


def build_outbound_graph(rt: AgentRuntime) -> CompiledStateGraph[Any, Any, Any, Any]:
    gtm = rt.gtm
    claims = rt.settings.claims

    async def research(state: OutboundState) -> OutboundState:
        lead = await gtm.leads.get(state["domain"])
        if lead is None or lead.tier is None:
            return {"status": "skipped", "detail": "lead not scored"}
        poor_fit = lead.tier == "D" and not state.get("preview")
        if lead.stage == GtmStage.DISQUALIFIED or poor_fit:
            return {"status": "skipped", "detail": f"tier {lead.tier}, stage {lead.stage}"}
        return {"tier": lead.tier, "revisions": 0, "problems": []}

    async def writer_input(domain: str, tier: str) -> WriterInput:
        company = await gtm.storage.get_company(domain)
        evidence = await gtm.leads.evidence(domain)
        query = " ".join(e.fact for e in evidence) or "vehicle photos"
        relevant = await select_claims(rt.memory, claims, query, k=3)
        if company is None:
            raise LookupError(f"company {domain} is missing")
        persona = pick_persona(await gtm.storage.list_contacts(domain))
        subject = None
        if rt.settings.experiments.subject_lines is not None:
            assigned = await SubjectExperiment(
                rt.settings.experiments.subject_lines, rt.outreach
            ).subject_for(domain)
            subject = assigned[1] if assigned else None
        return WriterInput(
            domain=domain,
            company_name=company.name,
            tier=tier,
            evidence=evidence,
            claims=relevant,
            sender_name=rt.settings.sender.name,
            audience=persona.audience if persona else None,
            subject=subject,
        )

    async def write(state: OutboundState) -> OutboundState:
        item = await writer_input(state["domain"], state["tier"])
        retry = state.get("problems") if state.get("revisions") else None
        draft, writer = await write_draft(rt.router, item, problems=retry)
        return {"draft": draft.model_dump(), "writer": writer}

    async def ground(state: OutboundState) -> OutboundState:
        draft = DraftContent.model_validate(state["draft"])
        problems = check_grounding(draft, await gtm.leads.evidence(state["domain"]), claims)
        return {"problems": problems}

    def after_ground(state: OutboundState) -> str:
        if not state["problems"]:
            return "critic"
        return "write" if state.get("revisions", 0) < MAX_REVISIONS else "save"

    async def critic(state: OutboundState) -> OutboundState:
        draft = DraftContent.model_validate(state["draft"])
        result = await critique(rt.router, draft, await gtm.leads.evidence(state["domain"]), claims)
        return {"critic": result.model_dump(), "problems": result.problems}

    def after_critic(state: OutboundState) -> str:
        verdict = state["critic"]["verdict"]
        if verdict == "revise" and state.get("revisions", 0) < MAX_REVISIONS:
            return "revise"
        return "save"

    async def revise(state: OutboundState) -> OutboundState:
        return {"revisions": state.get("revisions", 0) + 1}

    async def save(state: OutboundState) -> OutboundState:
        draft = DraftContent.model_validate(state["draft"])
        evidence = await gtm.leads.evidence(state["domain"])
        problems = check_grounding(draft, evidence, claims)
        writer = state.get("writer", "unknown")
        critic_result = state.get("critic")
        if problems and writer != TEMPLATE_WRITER:
            # The model could not produce a fully sourced email after its retry: use the
            # template, which follows the same strategy and only states sourced facts.
            fallback = template_draft(await writer_input(state["domain"], state["tier"]))
            if not check_grounding(fallback, evidence, claims):
                log.info("writer.fallback_to_template", domain=state["domain"], model=writer)
                draft, problems, critic_result = fallback, [], None
                writer = f"{TEMPLATE_WRITER} (after {writer} failed the fact check)"
        verdict = (critic_result or {}).get("verdict", "unreviewed")
        if problems:
            status = "rejected_grounding"
        elif verdict == "block":
            status = "blocked_by_critic"
        else:
            status = "awaiting_approval"
        row = await rt.outreach.add_draft(
            state["domain"],
            draft,
            writer=writer,
            status=status,
            grounding=problems,
            step=state.get("step", 1),
            critic=critic_result,
        )
        await gtm.leads.set_stage(
            state["domain"],
            GtmStage.AWAITING_APPROVAL if status == "awaiting_approval" else GtmStage.DRAFTED,
        )
        return {"draft_id": row.id, "status": status, "problems": problems}

    async def auto_check(state: OutboundState) -> OutboundState:
        row = await rt.outreach.draft(state["draft_id"])
        if row is None:
            raise LookupError(f"draft {state['draft_id']} is missing")
        verdict = (state.get("critic") or {}).get("verdict", "unreviewed")
        if await rt.autonomy.may_auto_send(
            tier=state["tier"],
            grounding_ok=row.grounding_ok,
            critic_verdict=verdict,
            draft_hash=row.content_hash,
        ):
            await rt.outreach.record_decision(row, "auto", by="autonomy-level-1", synthetic=True)
            await rt.outreach.set_draft_status(row.id, "approved")
            return {"status": "approved", "detail": "auto-approved (level 1)"}
        return {"status": "awaiting_approval"}

    graph = StateGraph(OutboundState)
    for name, node in (
        ("research", research),
        ("write", write),
        ("ground", ground),
        ("critic", critic),
        ("revise", revise),
        ("save", save),
        ("auto_check", auto_check),
        ("approval", _approval_node(rt)),
        ("send", _send_node(rt)),
        ("crm", _crm_node(rt)),
    ):
        graph.add_node(name, node)
    graph.add_edge(START, "research")
    graph.add_conditional_edges(
        "research", lambda s: END if s.get("status") == "skipped" else "write"
    )
    graph.add_edge("write", "ground")
    graph.add_conditional_edges(
        "ground", after_ground, {"critic": "critic", "write": "revise_for_ground", "save": "save"}
    )
    graph.add_node("revise_for_ground", revise)
    graph.add_edge("revise_for_ground", "write")
    graph.add_conditional_edges("critic", after_critic, {"revise": "revise", "save": "save"})
    graph.add_edge("revise", "write")
    graph.add_conditional_edges(
        "save", lambda s: "auto_check" if s["status"] == "awaiting_approval" else "crm"
    )
    graph.add_conditional_edges(
        "auto_check", lambda s: "send" if s["status"] == "approved" else "approval"
    )
    _finish_edges(graph)
    return graph.compile(checkpointer=rt.checkpointer)


def booking_urls(rt: AgentRuntime) -> tuple[str, ...]:
    return (rt.settings.booking_url,) if rt.settings.booking_url else ()


def build_reply_graph(rt: AgentRuntime) -> CompiledStateGraph[Any, Any, Any, Any]:
    async def save(state: OutboundState) -> OutboundState:
        draft = DraftContent.model_validate(state["draft"])
        evidence = await rt.gtm.leads.evidence(state["domain"])
        problems = check_grounding(
            draft, evidence, rt.settings.claims, allowed_urls=booking_urls(rt)
        )
        row = await rt.outreach.add_draft(
            state["domain"],
            draft,
            writer=state.get("writer", "reply-template"),
            status="awaiting_approval" if not problems else "rejected_grounding",
            grounding=problems,
            step=state["step"],
            kind=state.get("kind", "reply"),
        )
        return {"draft_id": row.id, "status": row.status, "problems": problems}

    graph = StateGraph(OutboundState)
    graph.add_node("save", save)
    graph.add_node("approval", _approval_node(rt))
    graph.add_node("send", _send_node(rt))
    graph.add_node("crm", _crm_node(rt))
    graph.add_edge(START, "save")
    graph.add_conditional_edges(
        "save", lambda s: "approval" if s["status"] == "awaiting_approval" else "crm"
    )
    _finish_edges(graph)
    return graph.compile(checkpointer=rt.checkpointer)


def _finish_edges(graph: StateGraph[Any, Any, Any, Any]) -> None:
    graph.add_conditional_edges(
        "approval", lambda s: "send" if s["status"] == "approved" else "crm"
    )
    graph.add_edge("send", "crm")
    graph.add_edge("crm", END)


def _approval_node(rt: AgentRuntime) -> Any:
    async def approval(state: OutboundState) -> OutboundState:
        # Nothing before this line may have side effects: the node re-runs on resume.
        decision: Decision = interrupt(
            {"draft_id": state["draft_id"], "domain": state["domain"], "kind": state.get("kind")}
        )
        row = await rt.outreach.draft(state["draft_id"])
        if row is None:
            raise LookupError(f"draft {state['draft_id']} is missing")
        by = decision.get("by", "operator")
        choice = decision.get("decision")
        if choice == "edited" and "content" in decision:
            edited = DraftContent.model_validate(decision["content"])
            evidence = await rt.gtm.leads.evidence(state["domain"])
            problems = check_grounding(edited, evidence, rt.settings.claims)
            new = await rt.outreach.add_draft(
                state["domain"],
                edited,
                writer=f"edited by {by}",
                status="approved" if not problems else "rejected_grounding",
                grounding=problems,
                step=row.step,
                kind=row.kind,
            )
            await rt.outreach.set_draft_status(row.id, "superseded")
            if problems:
                await rt.outreach.record_decision(
                    new, "rejected", by="fact-check", reason="; ".join(problems)
                )
                return {"status": "rejected", "draft_id": new.id, "problems": problems}
            await rt.outreach.record_decision(
                new, "edited", by=by, reason=decision.get("reason", "")
            )
            return {"status": "approved", "draft_id": new.id}
        if choice == "approved":
            await rt.outreach.record_decision(row, "approved", by=by)
            await rt.outreach.set_draft_status(row.id, "approved")
            return {"status": "approved"}
        await rt.outreach.record_decision(
            row,
            "rejected",
            by=by,
            reason=decision.get("reason", ""),
            factual=bool(decision.get("factual")),
        )
        await rt.outreach.set_draft_status(row.id, "rejected")
        if row.kind == "outbound":
            # Held: a rejected lead is not drafted again automatically.
            await rt.gtm.leads.set_stage(state["domain"], GtmStage.DRAFTED)
        return {"status": "rejected"}

    return approval


def _send_node(rt: AgentRuntime) -> Any:
    async def send(state: OutboundState) -> OutboundState:
        row = await rt.outreach.draft(state["draft_id"])
        company = await rt.gtm.storage.get_company(state["domain"])
        if row is None or company is None:
            return {"status": "failed", "detail": "draft or company missing"}
        result = await rt.gate.send(row, company, in_reply_to=state.get("in_reply_to"))
        if not result.allowed:
            return {"status": f"refused:{result.check}", "detail": result.reason}
        if row.kind == "outbound":
            await rt.gtm.leads.set_stage(state["domain"], GtmStage.SENT)
        return {"status": "sent", "sent_path": str(result.path), "detail": result.reason}

    return send


def _crm_node(rt: AgentRuntime) -> Any:
    async def crm(state: OutboundState) -> OutboundState:
        """Mirror the outcome in the CRM. A CRM failure is logged and never undoes a step."""
        lead = await rt.gtm.leads.get(state["domain"])
        company = await rt.gtm.storage.get_company(state["domain"])
        if lead is None or company is None:
            return {}
        try:
            await rt.gtm.crm.upsert_company(
                CrmCompany(
                    domain=lead.domain,
                    name=company.name[:200],
                    stage=GtmStage(lead.stage),
                    icp_score=lead.score,
                    icp_tier=lead.tier,
                )
            )
            if (deal_stage := DEAL_STAGE_FOR.get(GtmStage(lead.stage))) is not None:
                await rt.gtm.crm.upsert_deal(
                    lead.domain, f"{company.name[:80]} - photo upgrade", deal_stage
                )
            status = state.get("status", "")
            if status in {"sent", "rejected", "blocked_by_critic", "rejected_grounding"} or (
                status.startswith("refused:")
            ):
                kind = state.get("kind", "outbound")
                await rt.gtm.crm.add_note(
                    lead.domain,
                    f"{kind.capitalize()} email: {status}",
                    f"Synthetic demo. Draft {state.get('draft_id')}. {state.get('detail', '')}",
                )
        except Exception as exc:  # the CRM is a copy; never fail the flow over it
            rt.crm_errors += 1
            log.warning("crm.sync_failed", domain=lead.domain, error=str(exc)[:200])
        return {}

    return crm
