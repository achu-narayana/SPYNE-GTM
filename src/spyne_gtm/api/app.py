"""FastAPI backend for the platform UI.

It listens on this machine only, and accepts browser requests from the frontend's local origin.
Every action goes through the same code paths as the commands: the safety gate still decides
what is written, and drafts still need approval. Nothing here can send real email.
"""

import asyncio
import json
import os
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, TypeVar

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from spyne_gtm.agents.automation import (
    AutomationSettings,
    is_due,
    last_run,
    live_research_allowed,
    load_settings,
    run_now,
    save_settings,
)
from spyne_gtm.agents.runtime import AgentRuntime, agent_runtime
from spyne_gtm.agents.strategy import choose_playbook, sequence_step
from spyne_gtm.api.auth import Auth, install_auth
from spyne_gtm.core.config import AppConfig, load_config
from spyne_gtm.core.log import configure_logging, get_logger
from spyne_gtm.core.storage import DocumentRow
from spyne_gtm.core.urls import normalize_domain
from spyne_gtm.crm.base import CrmRefused
from spyne_gtm.monitor.graph import build_graph
from spyne_gtm.monitor.store import WatchStore
from spyne_gtm.outreach.safety import choose_recipient
from spyne_gtm.outreach.store import ReplyRow
from spyne_gtm.sales.demo import is_reserved_domain
from spyne_gtm.sales.groups import GroupStore
from spyne_gtm.sales.personas import pick_persona

log = get_logger(__name__)
T = TypeVar("T")
ModelMode = Literal["auto", "fake", "none"]
#: Test copies go only to the allow-listed inboxes; this keeps them from flooding them.
TEST_SENDS_PER_DAY = 30
FRONTEND_ORIGINS = ["http://localhost:5173", "http://127.0.0.1:5173"]


@dataclass
class Job:
    id: str
    kind: str
    target: str
    status: str = "running"
    started: float = field(default_factory=time.time)
    finished: float | None = None
    steps: list[str] = field(default_factory=list)
    result: dict[str, Any] | None = None
    error: str | None = None


class State:
    def __init__(self, config_dir: Path | None) -> None:
        self.config_dir = config_dir
        self.jobs: dict[str, Job] = {}
        self.audit_lock = asyncio.Lock()
        self.automation_lock = asyncio.Lock()
        self.test_sends: list[tuple[float, str]] = []
        self._emails: tuple[float, dict[str, dict[str, Any]]] = (-1.0, {})
        self.tasks: set[asyncio.Task[None]] = set()

    def prepared_emails(self) -> dict[str, dict[str, Any]]:
        """Personalised emails written ahead of time (scripts/prepare_emails.py)."""
        path = Path(self.config().root) / "data_public" / "emails.jsonl"
        if not path.is_file():
            return {}
        stamp = path.stat().st_mtime
        if stamp != self._emails[0]:
            rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x]
            self._emails = (stamp, {str(r["domain"]): r for r in rows})
        return self._emails[1]

    def config(self) -> AppConfig:
        return load_config(self.config_dir)


def create_app(config_dir: Path | None = None) -> FastAPI:
    state = State(config_dir)
    config = state.config()
    configure_logging(
        config.settings.logging.level, json_output=config.settings.logging.json_output
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        checker = asyncio.create_task(_automation_loop(state))
        try:
            yield
        finally:
            checker.cancel()

    app = FastAPI(title="Spyne GTM platform API", version="0.1.0", lifespan=lifespan)
    install_auth(
        app,
        Auth(
            config.secrets.app_password.get_secret_value() if config.secrets.app_password else None,
            config.secrets.session_secret.get_secret_value()
            if config.secrets.session_secret
            else None,
        ),
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=FRONTEND_ORIGINS,
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type"],
        allow_credentials=True,
    )

    async def with_rt(
        work: Callable[[AgentRuntime], Awaitable[T]],
        *,
        model: ModelMode = "none",
        local_crm: bool = False,
    ) -> T:
        try:
            async with agent_runtime(state.config(), model_mode=model, local_crm=local_crm) as rt:
                return await work(rt)
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from None
        except (CrmRefused, ValueError) as exc:
            raise HTTPException(400, str(exc)) from None

    # -- overview -------------------------------------------------------------

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        cfg = state.config()
        return {
            "ok": True,
            "crawler_contact_set": cfg.has_contact_in_user_agent,
            "live_audits": os.environ.get("GTM_LIVE_AUDIT", "on").lower() != "off",
            "models": [
                k
                for k in ("groq_api_key", "openrouter_api_key", "gemini_api_key")
                if getattr(cfg.secrets, k)
            ],
            "crm": "compai" if cfg.secrets.crm_api_key else "local",
            "tracing": bool(cfg.secrets.langfuse_public_key),
            "delivery": (cfg.secrets.delivery_mode or "file").lower(),
            "test_inboxes": len([a for a in (cfg.secrets.test_inbox or "").split(",") if "@" in a]),
        }

    @app.get("/api/summary")
    async def summary() -> dict[str, Any]:
        from spyne_gtm.agents.campaign import report

        return await with_rt(report)

    # -- leads ----------------------------------------------------------------------

    @app.get("/api/leads")
    async def leads(stage: str | None = None, tier: str | None = None) -> list[dict[str, Any]]:
        async def work(rt: AgentRuntime) -> list[dict[str, Any]]:
            groups = await GroupStore(rt.gtm.database).all()
            prepared = state.prepared_emails()
            companies = await rt.gtm.storage.get_companies()
            out = []
            for row in await rt.gtm.leads.all_leads():
                if (stage and row.stage != stage) or (tier and row.tier != tier):
                    continue
                company = companies.get(row.domain)
                if company is None:
                    continue
                location = company.locations[0] if company.locations else None
                vendors = [
                    t.name for t in company.tech_stack if t.category in {"photo_vendor", "spin_360"}
                ]
                group = groups.get(row.domain)
                out.append(
                    {
                        "domain": row.domain,
                        "name": company.name,
                        "stage": row.stage,
                        "tier": row.tier,
                        "score": row.score,
                        "city": location.city if location else None,
                        "region": location.region if location else None,
                        "vendors": vendors,
                        "group": group.group_name if group else None,
                        "real": not row.domain.endswith(".test"),
                        "photos": company.photo_audit.avg_photos_per_vdp
                        if company.photo_audit
                        else None,
                        "inventory": company.inventory_count,
                        "has_email": bool(company.emails),
                        "has_phone": bool(company.phone),
                        "has_linkedin": "linkedin" in company.socials,
                        "email_ready": row.domain in prepared,
                    }
                )
            return out

        return await with_rt(work)

    @app.get("/api/leads/{domain}")
    async def lead(domain: str) -> dict[str, Any]:
        async def work(rt: AgentRuntime) -> dict[str, Any]:
            row = await rt.gtm.leads.get(domain)
            company = await rt.gtm.storage.get_company(domain)
            if row is None or company is None:
                raise LookupError(f"no lead {domain}")
            score = await rt.gtm.leads.score(domain)
            persona = pick_persona(await rt.gtm.storage.list_contacts(domain))
            posts = await WatchStore(rt.gtm.database).posts(domain)
            alerts = [
                a for a in await WatchStore(rt.gtm.database).alerts(limit=500) if a.domain == domain
            ]
            drafts = [d for d in await rt.outreach.drafts() if d.domain == domain]
            group = (await GroupStore(rt.gtm.database).all()).get(domain)
            signals = await rt.gtm.storage.list_signals(domain)
            sendable = is_reserved_domain(domain)
            recipient = choose_recipient(company, rt.gtm.guard) if sendable else None
            mailboxes = [e for e in company.emails if rt.gtm.guard.is_generic_email(e)]
            evidence = await rt.gtm.leads.evidence(domain)
            days = [0, *rt.settings.followups.days]
            return {
                "domain": domain,
                "name": company.name,
                "stage": row.stage,
                "tier": row.tier,
                "score": row.score,
                "real": not domain.endswith(".test"),
                "phone": company.phone,
                "emails": mailboxes,
                "website": f"https://{domain}/",
                "socials": company.socials,
                "careers_url": company.careers_url,
                "inventory_urls": company.inventory_urls[:3],
                "company_type": company.type.value if company.type else None,
                "sources": sorted({s.source_url for s in company.sources})[:8],
                "sending": {
                    "allowed": sendable,
                    "to": recipient or (mailboxes[0] if mailboxes else None),
                    "note": (
                        "Invented demo dealer: an approved email passes the safety gate and is"
                        " written to the outbox."
                        if sendable
                        else "Real dealer: emails are written and checked, but the safety gate"
                        " never sends to real dealers in this demo, so they stay as previews."
                    ),
                },
                "locations": [loc.model_dump() for loc in company.locations[:2]],
                "tech": [{"name": t.name, "category": t.category} for t in company.tech_stack],
                "photo_audit": company.photo_audit.model_dump() if company.photo_audit else None,
                "inventory": company.inventory_count,
                "scoring": score.model_dump() if score else None,
                "evidence": [e.model_dump() for e in evidence],
                "prepared_email": state.prepared_emails().get(domain),
                "strategy": {
                    "first_email": choose_playbook(evidence).as_dict(),
                    "sequence": [
                        {"step": i + 1, "day": day, **sequence_step(i + 1)}
                        for i, day in enumerate(days[:3])
                    ],
                },
                "persona": persona.audience if persona else None,
                "group": group.group_name if group else None,
                "signals": [
                    {
                        "type": s.type.value,
                        "text": s.text,
                        "url": s.url,
                        "date": s.published_at.isoformat() if s.published_at else None,
                    }
                    for s in signals[:12]
                ],
                "posts": [
                    {"title": p.title, "url": p.url, "signals": json.loads(p.signals_json)}
                    for p in posts[:8]
                ],
                "alerts": [{"title": a.title, "kind": a.kind, "read": a.read} for a in alerts[:8]],
                "drafts": [
                    {"id": d.id, "status": d.status, "kind": d.kind, "subject": d.content.subject}
                    for d in drafts
                ],
            }

        return await with_rt(work)

    # -- drafts and approvals ------------------------------------------------

    @app.get("/api/drafts")
    async def drafts(status: str | None = None) -> list[dict[str, Any]]:
        async def work(rt: AgentRuntime) -> list[dict[str, Any]]:
            rows = await rt.outreach.drafts(status=status)
            return [
                {
                    "id": r.id,
                    "domain": r.domain,
                    "kind": r.kind,
                    "step": r.step,
                    "status": r.status,
                    "writer": r.writer,
                    "subject": r.content.subject,
                    "created_at": r.created_at,
                }
                for r in reversed(rows)
            ]

        return await with_rt(work)

    @app.get("/api/drafts/{draft_id}")
    async def draft(draft_id: int) -> dict[str, Any]:
        async def work(rt: AgentRuntime) -> dict[str, Any]:
            row = await rt.outreach.draft(draft_id)
            if row is None:
                raise LookupError(f"no draft {draft_id}")
            facts = await rt.gtm.leads.evidence(row.domain)
            evidence = {e.id: e for e in facts}
            content = row.content
            step = sequence_step(row.step)
            playbook = choose_playbook(facts) if row.kind == "outbound" else None
            return {
                "id": row.id,
                "domain": row.domain,
                "kind": row.kind,
                "step": row.step,
                "status": row.status,
                "writer": row.writer,
                "subject": content.subject,
                "body": content.body,
                "sentences": [
                    {
                        **s.model_dump(),
                        "sources": [
                            {"id": i, "fact": evidence[i].fact, "url": evidence[i].source_url}
                            for i in s.evidence_ids
                            if i in evidence
                        ]
                        + (
                            [
                                {
                                    "id": s.claim_id,
                                    "fact": rt.settings.claims.get(s.claim_id, ""),
                                    "url": None,
                                }
                            ]
                            if s.claim_id
                            else []
                        ),
                    }
                    for s in content.sentences
                ],
                "strategy": {
                    **step,
                    "playbook": playbook.name if playbook else None,
                    "framework": playbook.framework if playbook else None,
                    "why": playbook.why if playbook else None,
                }
                if row.kind in {"outbound", "followup"}
                else None,
                "fact_check": json.loads(row.grounding_json),
                "critic": json.loads(row.critic_json) if row.critic_json else None,
            }

        return await with_rt(work)

    class Decision(BaseModel):
        decision: Literal["approved", "rejected", "edited"]
        reason: str = ""
        factual: bool = False
        content: dict[str, Any] | None = None

    @app.post("/api/drafts/{draft_id}/decision")
    async def decide_draft(draft_id: int, body: Decision) -> dict[str, Any]:
        from spyne_gtm.agents.campaign import decide

        payload: dict[str, Any] = {
            "decision": body.decision,
            "by": "platform",
            "reason": body.reason,
            "factual": body.factual,
        }
        if body.content is not None:
            payload["content"] = body.content

        async def work(rt: AgentRuntime) -> dict[str, Any]:
            return (await decide(rt, draft_id, payload)).__dict__  # type: ignore[arg-type]

        return await with_rt(work)

    class CampaignRequest(BaseModel):
        tiers: list[Literal["A", "B", "C"]] = ["A", "B"]
        limit: int = Field(default=5, ge=1, le=30)
        model: ModelMode = "auto"
        domains: list[str] = Field(default_factory=list, max_length=10)

    @app.post("/api/campaign")
    async def campaign(body: CampaignRequest) -> list[dict[str, Any]]:
        from spyne_gtm.agents.campaign import run_campaign

        async def work(rt: AgentRuntime) -> list[dict[str, Any]]:
            runs = await run_campaign(
                rt, tiers=tuple(body.tiers), limit=body.limit, domains=tuple(body.domains)
            )
            return [r.__dict__ for r in runs]

        return await with_rt(work, model=body.model)

    # -- replies, alerts, graph -----------------------------------------------

    @app.get("/api/replies")
    async def replies() -> list[dict[str, Any]]:
        async def work(rt: AgentRuntime) -> list[dict[str, Any]]:
            async with rt.outreach.db.read() as session:
                rows = list(
                    (await session.execute(select(ReplyRow).order_by(ReplyRow.id.desc()))).scalars()
                )
            return [
                {
                    "id": r.id,
                    "domain": r.domain,
                    "label": r.label,
                    "by": r.decided_by,
                    "confidence": r.confidence,
                    "text": r.text[:400],
                    "flags": json.loads(r.flags_json),
                }
                for r in rows
            ]

        return await with_rt(work)

    @app.get("/api/alerts")
    async def alerts() -> list[dict[str, Any]]:
        async def work(rt: AgentRuntime) -> list[dict[str, Any]]:
            rows = await WatchStore(rt.gtm.database).alerts(limit=100)
            return [
                {
                    "id": a.id,
                    "domain": a.domain,
                    "kind": a.kind,
                    "title": a.title,
                    "detail": a.detail,
                    "read": a.read,
                    "at": a.at,
                }
                for a in rows
            ]

        return await with_rt(work)

    @app.post("/api/alerts/read")
    async def alerts_read() -> dict[str, int]:
        return {"marked": await with_rt(lambda rt: WatchStore(rt.gtm.database).mark_read())}

    @app.get("/api/graph")
    async def graph() -> dict[str, Any]:
        return await with_rt(lambda rt: build_graph(rt.gtm))

    @app.get("/api/analytics")
    async def analytics() -> dict[str, Any]:
        return await with_rt(_analytics)

    # -- controls ----------------------------------------------------------------

    @app.get("/api/controls")
    async def controls() -> dict[str, Any]:
        async def work(rt: AgentRuntime) -> dict[str, Any]:
            status = await rt.autonomy.status()
            test = rt.settings.experiments.subject_lines
            experiment = None
            if test is not None:
                from spyne_gtm.outreach.experiments import SubjectExperiment

                s = await SubjectExperiment(test, rt.outreach).status()
                experiment = {
                    "ready": s.ready,
                    "reason": s.reason,
                    "winner": s.winner,
                    "variants": [{**v.__dict__, "rate": v.rate} for v in s.variants],
                }
            return {
                "kill_switch": await rt.gate.killed(),
                "autonomy": {
                    "level": status.level,
                    "eligible": status.eligible,
                    "missing": status.reasons,
                    "stats": status.stats,
                },
                "experiment": experiment,
                "limits": rt.settings.limits.model_dump(),
                "sender": rt.settings.sender.model_dump(),
            }

        return await with_rt(work)

    class KillRequest(BaseModel):
        on: bool

    @app.post("/api/kill")
    async def kill(body: KillRequest) -> dict[str, Any]:
        from spyne_gtm.outreach.safety import KILL_SETTING

        await with_rt(lambda rt: rt.outreach.set_setting(KILL_SETTING, "on" if body.on else "off"))
        return {"kill_switch": body.on}

    # -- prepared emails and test copies ----------------------------------------------

    @app.get("/api/emails")
    async def emails() -> list[dict[str, Any]]:
        async def work(rt: AgentRuntime) -> list[dict[str, Any]]:
            out = []
            companies = await rt.gtm.storage.get_companies()
            leads = {row.domain: row for row in await rt.gtm.leads.all_leads()}
            for domain, mail in state.prepared_emails().items():
                company = companies.get(domain)
                lead = leads.get(domain)
                if company is None or lead is None:
                    continue
                out.append(
                    {
                        **mail,
                        "name": company.name,
                        "tier": lead.tier,
                        "score": lead.score,
                        "real": not domain.endswith(".test"),
                        "to": next(
                            (e for e in company.emails if rt.gtm.guard.is_generic_email(e)), None
                        ),
                    }
                )
            return sorted(out, key=lambda m: -(m["score"] or 0))

        return await with_rt(work)

    @app.post("/api/leads/{domain}/test-send")
    async def test_send(domain: str) -> dict[str, Any]:
        from spyne_gtm.agents.runtime import make_delivery
        from spyne_gtm.outreach.compose import compose, verify_message
        from spyne_gtm.outreach.models import DraftContent, Sentence
        from spyne_gtm.outreach.transport import FileOnly, record_delivery

        now = time.time()
        state.test_sends = [(t, d) for t, d in state.test_sends if now - t < 86400]
        if len(state.test_sends) >= TEST_SENDS_PER_DAY:
            raise HTTPException(429, f"test copies are limited to {TEST_SENDS_PER_DAY} a day")
        if any(d == domain and now - t < 300 for t, d in state.test_sends):
            raise HTTPException(429, "a test copy for this dealer was sent a moment ago")
        mail = state.prepared_emails().get(domain)
        if mail is None:
            raise HTTPException(404, "no prepared email for this dealer")
        try:
            delivery = make_delivery(state.config())
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
        if isinstance(delivery, FileOnly):
            raise HTTPException(
                409,
                "test sending is not set up on this server (GTM_DELIVERY_MODE=smtp_test,"
                " GTM_SMTP_USER, GTM_SMTP_PASSWORD, GTM_TEST_INBOX)",
            )

        async def work(rt: AgentRuntime) -> dict[str, Any]:
            company = await rt.gtm.storage.get_company(domain)
            if company is None:
                raise LookupError(f"no lead {domain}")
            content = DraftContent(
                subject=mail["subject"],
                sentences=[
                    Sentence(
                        text=s["text"],
                        is_courtesy=not s["sources"],
                        evidence_ids=[x["id"] for x in s["sources"] if x["id"].startswith("E")],
                        claim_id=next(
                            (x["id"] for x in s["sources"] if x["id"].startswith("C")), None
                        ),
                    )
                    for s in mail["sentences"]
                ],
            )
            mailbox = next((e for e in company.emails if rt.gtm.guard.is_generic_email(e)), None)
            intended = mailbox or "no-public-mailbox@invalid"
            message = compose(content, rt.settings.sender, intended)
            if problems := verify_message(message, rt.settings.sender):
                raise ValueError("; ".join(problems))
            result = await delivery.deliver(message, intended)
            await record_delivery(rt.gtm.database, str(message["Message-ID"]), intended, result)
            return {
                "delivered": result.delivered,
                "detail": result.detail,
                "inboxes": len(getattr(delivery, "test_inboxes", [])),
                "dealer_mailbox": mailbox,
            }

        out = await with_rt(work)
        if out["delivered"]:
            state.test_sends.append((now, domain))
        return out

    # -- email autopilot -------------------------------------------------------------

    @app.get("/api/automation")
    async def automation() -> dict[str, Any]:
        async def work(rt: AgentRuntime) -> dict[str, Any]:
            settings = await load_settings(rt)
            last = await last_run(rt)
            running = next(
                (
                    j.id
                    for j in state.jobs.values()
                    if j.kind == "automation" and j.status == "running"
                ),
                None,
            )
            return {
                "settings": settings.model_dump(),
                "last_run": last,
                "next_due": (float(last["at"]) + 24 * 3600)
                if (settings.enabled and last)
                else None,
                "running_job": running,
                "research": live_research_allowed(rt),
                "followup_days": rt.settings.followups.days,
                "sender": rt.settings.sender.model_dump(),
            }

        return await with_rt(work)

    @app.post("/api/automation")
    async def save_automation(body: AutomationSettings) -> dict[str, Any]:
        await with_rt(lambda rt: save_settings(rt, body))
        return {"settings": body.model_dump()}

    @app.post("/api/automation/run")
    async def run_automation() -> dict[str, Any]:
        if state.automation_lock.locked():
            raise HTTPException(429, "the autopilot is already running")
        return {"job": _start_automation(state, "manual").id}

    # -- live audit ("try it on a dealer site") ----------------------------------

    class AuditRequest(BaseModel):
        url: str = Field(min_length=4, max_length=300)

    @app.post("/api/audit")
    async def start_audit(body: AuditRequest) -> dict[str, Any]:
        if os.environ.get("GTM_LIVE_AUDIT", "on").lower() == "off":
            # Small hosts (e.g. a free 512 MB server) cannot run the browser an audit needs.
            raise HTTPException(503, "live audits are switched off on this server")
        cfg = state.config()
        try:
            domain = normalize_domain(body.url)
        except ValueError:
            raise HTTPException(400, "that is not a website address") from None
        if not cfg.has_contact_in_user_agent:
            raise HTTPException(400, "set a contact in the crawler User-Agent first")
        if state.audit_lock.locked():
            raise HTTPException(429, "an audit is already running; try again shortly")
        job = Job(id=uuid.uuid4().hex[:12], kind="audit", target=domain)
        state.jobs[job.id] = job
        task = asyncio.create_task(_run_audit(state, job))
        state.tasks.add(task)
        task.add_done_callback(state.tasks.discard)
        return {"job": job.id, "domain": domain}

    @app.get("/api/jobs/{job_id}")
    async def job(job_id: str) -> dict[str, Any]:
        found = state.jobs.get(job_id)
        if found is None:
            raise HTTPException(404, "no such job")
        pages = 0
        if found.status == "running":
            pages = await with_rt(lambda rt: _pages_read(rt, found.target, found.started))
        return {
            "id": found.id,
            "status": found.status,
            "target": found.target,
            "elapsed": round((found.finished or time.time()) - found.started),
            "pages_read": pages,
            "steps": found.steps,
            "result": found.result,
            "error": found.error,
        }

    _mount_frontend(app, Path(config.root) / "frontend" / "dist")
    return app


def _mount_frontend(app: FastAPI, dist: Path) -> None:
    """Serve the built frontend (npm run build) from the same address as the API.

    Unknown paths that are not under /api get index.html, so links such as /app/leads work
    when opened directly. Without a build, only the API is served.
    """
    index = dist / "index.html"
    if not index.is_file():
        log.info("api.frontend_not_built", hint="run npm run build in frontend/")
        return
    if (dist / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")
    root = dist.resolve()

    @app.get("/{path:path}", include_in_schema=False)
    async def frontend(path: str) -> FileResponse:
        if path.startswith("api/"):
            raise HTTPException(404, "not found")
        candidate = (root / path).resolve()
        if path and candidate.is_file() and candidate.is_relative_to(root):
            return FileResponse(candidate)
        return FileResponse(index)


async def _analytics(rt: AgentRuntime) -> dict[str, Any]:
    """Aggregates for the analytics page. All counts come from the local database."""
    from collections import Counter
    from datetime import UTC, datetime

    from spyne_gtm.llm.quota import UsageRow
    from spyne_gtm.outreach.store import ApprovalRow, GateLogRow, OutboxRow

    leads = await rt.gtm.leads.all_leads()
    drafts = await rt.outreach.drafts()
    async with rt.gtm.database.read() as session:
        outbox = list((await session.execute(select(OutboxRow))).scalars())
        replies = list((await session.execute(select(ReplyRow))).scalars())
        approvals = list((await session.execute(select(ApprovalRow))).scalars())
        gate = list((await session.execute(select(GateLogRow))).scalars())
        usage = list((await session.execute(select(UsageRow))).scalars())

    active = [lead for lead in leads if lead.stage != "disqualified"]
    drafted = {d.domain for d in drafts if d.kind == "outbound"}
    sent = {o.domain for o in outbox if o.kind == "outbound" and o.step == 1}
    replied = {r.domain for r in replies if r.domain}
    positive = {r.domain for r in replies if r.domain and r.label in {"interested", "question"}}
    meetings = {lead.domain for lead in leads if lead.stage == "meeting"}
    funnel = [
        {"stage": "Scored", "count": len(active)},
        {"stage": "Drafted", "count": len(drafted)},
        {"stage": "Sent", "count": len(sent)},
        {"stage": "Replied", "count": len(replied)},
        {"stage": "Positive", "count": len(positive)},
        {"stage": "Meeting", "count": len(meetings)},
    ]
    counts = [0] * 10
    for lead in leads:
        if lead.score is not None:
            counts[min(lead.score // 10, 9)] += 1
    bins = [{"range": f"{lo * 10}-{lo * 10 + 9}", "count": n} for lo, n in enumerate(counts)]

    def day(ts: float) -> str:
        return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%d")

    per_day: dict[str, Counter[str]] = {}
    for row in outbox:
        per_day.setdefault(day(row.sent_at), Counter())[row.kind] += 1
    models: dict[str, dict[str, int]] = {}
    for use in usage:
        entry = models.setdefault(
            f"{use.provider}/{use.model}", {"requests": 0, "tokens": 0, "failed": 0}
        )
        entry["requests"] += 1
        entry["tokens"] += use.tokens
        entry["failed"] += 0 if use.ok else 1
    human = [a for a in approvals if a.decision != "auto"]
    gate_counts = Counter("sent" if g.allowed else g.check for g in gate)
    sent_count = len([o for o in outbox if o.kind == "outbound"])
    labels = Counter(r.label for r in replies)
    return {
        "kpis": {
            "leads": len(leads),
            "tier_a": sum(lead.tier == "A" for lead in leads),
            "real_sites": sum(not lead.domain.endswith(".test") for lead in leads),
            "emails_written": len(outbox),
            "positive_reply_rate": len(positive) / len(sent) if sent else None,
            "unedited_approval_rate": (sum(a.decision == "approved" for a in human) / len(human))
            if human
            else None,
            "bounce_rate": labels.get("bounce", 0) / sent_count if sent_count else None,
            "model_requests": len(usage),
        },
        "funnel": funnel,
        "tiers": [
            {"tier": t, "count": sum(lead.tier == t for lead in leads)}
            for t in ("A", "B", "C", "D")
        ],
        "score_bins": bins,
        "replies": [{"label": k, "count": v} for k, v in labels.most_common()],
        "emails_per_day": [
            {"day": d, **{k: c.get(k, 0) for k in ("outbound", "followup", "reply")}}
            for d, c in sorted(per_day.items())
        ],
        "models": sorted(
            ({"model": m, **v} for m, v in models.items()), key=lambda row: -row["tokens"]
        ),
        "gate": [{"check": k, "count": v} for k, v in gate_counts.most_common()],
        "writers": [
            {"writer": k, "count": v} for k, v in Counter(d.writer for d in drafts).most_common()
        ],
    }


async def _pages_read(rt: AgentRuntime, domain: str, since: float) -> int:
    async with rt.gtm.database.read() as session:
        query = (
            select(func.count())
            .select_from(DocumentRow)
            .where(DocumentRow.url.contains(domain), DocumentRow.fetched_at >= since - 1)
        )
        return int((await session.execute(query)).scalar_one())


def _start_automation(state: State, trigger: str) -> Job:
    job = Job(id=uuid.uuid4().hex[:12], kind="automation", target="autopilot")
    state.jobs[job.id] = job
    task = asyncio.create_task(_run_automation(state, job, trigger))
    state.tasks.add(task)
    task.add_done_callback(state.tasks.discard)
    return job


async def _run_automation(state: State, job: Job, trigger: str) -> None:
    """One autopilot run: rescore, personalised first emails, follow-ups, report."""
    async with state.automation_lock:
        try:
            job.steps.append("Rescoring leads and rebuilding dealer groups")
            async with agent_runtime(state.config(), model_mode="auto", local_crm=True) as rt:
                settings = await load_settings(rt)
                job.steps.append(
                    f"Writing personalised emails for up to {settings.daily_limit} dealers"
                    f" in tier {', '.join(settings.tiers)}"
                )
                job.result = await run_now(rt, settings, trigger=trigger)
            job.steps.append("Done: new drafts are waiting in Approvals")
            job.status = "done"
        except Exception as exc:  # report, never crash the server
            log.warning("api.automation_failed", error=str(exc)[:200])
            job.status, job.error = "failed", f"{type(exc).__name__}: {str(exc)[:200]}"
        finally:
            job.finished = time.time()


async def _automation_loop(state: State, every: float = 300.0) -> None:
    """Every few minutes, start the autopilot if it is switched on and a day has passed."""
    while True:
        await asyncio.sleep(every)
        try:
            if state.automation_lock.locked():
                continue
            async with agent_runtime(state.config(), model_mode="none", local_crm=True) as rt:
                due = is_due(await load_settings(rt), await last_run(rt), time.time())
            if due:
                _start_automation(state, "schedule")
        except Exception as exc:  # keep checking
            log.warning("api.automation_check_failed", error=str(exc)[:200])


async def _run_audit(state: State, job: Job) -> None:
    """Audit one site with the real crawler (robots.txt, rate limits and blocklist apply)."""
    from spyne_gtm.pipelines.dealer_site_audit import audit_site
    from spyne_gtm.pipelines.runtime import build_services

    async with state.audit_lock:
        try:
            config = state.config()
            config.settings.crawl.max_pages_per_domain = min(
                config.settings.crawl.max_pages_per_domain, 12
            )
            job.steps.append("Checking robots.txt and the blocklist")
            async with build_services(config) as services:
                job.steps.append("Reading the home page, inventory and vehicle pages")
                result = await audit_site(services, f"https://{job.target}/")
            job.steps.append("Scoring against the ICP rules")
            async with agent_runtime(config, model_mode="none", local_crm=True) as rt:
                await rt.gtm.leads.adopt_companies()
                await rt.gtm.leads.score_all(rt.gtm.rules)
                lead = await rt.gtm.leads.get(job.target)
                score = await rt.gtm.leads.score(job.target)
                evidence = await rt.gtm.leads.evidence(job.target)
            job.result = {
                "status": result.status.value,
                "reason": result.reason,
                "pages": len(result.pages),
                "tier": lead.tier if lead else None,
                "score": lead.score if lead else None,
                "reasons": [r.model_dump() for r in score.reasons] if score else [],
                "evidence": [e.fact for e in evidence][:10],
            }
            job.status = "done"
            job.steps.append("Done")
        except Exception as exc:  # report, never crash the server
            log.warning("api.audit_failed", target=job.target, error=str(exc)[:200])
            job.status, job.error = "failed", f"{type(exc).__name__}: {str(exc)[:200]}"
        finally:
            job.finished = time.time()
