"""Follow-up emails when a first email gets no reply.

Step 2 goes out ``followups.days[0]`` days after the first email, step 3 after
``followups.days[1]``, and so on. A follow-up is drafted only while the lead is still
"sent" (no reply of any kind, not unsubscribed or bounced). Like replies, follow-ups always
need a person's approval, go through the safety gate, and thread under the first email.
"""

from datetime import datetime
from typing import Any

from spyne_gtm.agents.campaign import _config as run_config
from spyne_gtm.agents.graph import build_reply_graph, thread_id
from spyne_gtm.agents.runtime import AgentRuntime
from spyne_gtm.core.models import utcnow
from spyne_gtm.crm.base import GtmStage
from spyne_gtm.outreach.models import DraftContent, Sentence
from spyne_gtm.outreach.store import OutboxRow
from spyne_gtm.sales.evidence import Evidence

#: The approved "checklist" offer in config/gtm.yaml, used by the nurture touch.
CHECKLIST = "C7"

KIND = "followup"
DAY = 86400.0


def _fresh_insight(evidence: list[Evidence], used: set[str]) -> Evidence | None:
    """A fact about the dealer that the first email did not use (for the nurture touch)."""
    for kind in ("has_video", "has_360", "image_width", "photos_per_vehicle", "inventory_count"):
        for e in evidence:
            if e.kind == kind and e.id not in used and not e.flags:
                if kind in {"has_video", "has_360"} and e.value != "no":
                    continue
                return e
    return None


def _insight_sentence(e: Evidence) -> str:
    return {
        "has_video": "One more thing I noticed: your vehicle pages do not show a video yet.",
        "has_360": "One more thing I noticed: your vehicle pages have no 360-degree view yet.",
        "image_width": f"One more thing I noticed: photos show about {e.value} pixels wide.",
        "photos_per_vehicle": f"One more thing I noticed: about {e.value} photos per vehicle.",
        "inventory_count": f"With about {e.value} vehicles listed, that is a lot of photos.",
    }.get(e.kind, e.fact)


def followup_draft(
    step: int,
    first_subject: str,
    sender_name: str,
    *,
    evidence: list[Evidence] | None = None,
    used_ids: set[str] | None = None,
    booking_url: str | None = None,
    claims: dict[str, str] | None = None,
) -> DraftContent:
    """Step 2 nurtures (a new insight and a useful checklist); step 3 closes politely and
    leaves a self-serve booking link, so the dealer can come back when it suits them."""
    first = sender_name.split()[0]
    subject = first_subject if first_subject.lower().startswith("re:") else f"Re: {first_subject}"
    if step == 2:
        sentences = [Sentence(text="Hello,", is_courtesy=True)]
        insight = _fresh_insight(evidence or [], used_ids or set())
        if insight is not None:
            sentences.append(Sentence(text=_insight_sentence(insight), evidence_ids=[insight.id]))
        if claims and CHECKLIST in claims:
            sentences.append(Sentence(text=claims[CHECKLIST], claim_id=CHECKLIST))
            sentences.append(Sentence(text="Want me to send it over?", is_courtesy=True))
        else:
            sentences.append(Sentence(text="Would a short call be useful?", is_courtesy=True))
        sentences.append(Sentence(text=f"Best, {first}", is_courtesy=True))
    else:
        sentences = [
            Sentence(text="Hello,", is_courtesy=True),
            Sentence(text="This is my last note on this.", is_courtesy=True),
        ]
        if booking_url:
            sentences.append(
                Sentence(
                    text=f"If it is useful later, you can pick a time that suits you: "
                    f"{booking_url}",
                    is_courtesy=True,
                )
            )
        sentences += [
            Sentence(
                text="If the timing is not right, no reply is needed and I will not "
                "follow up again.",
                is_courtesy=True,
            ),
            Sentence(text=f"Best, {first}", is_courtesy=True),
        ]
    return DraftContent(subject=subject[:120], sentences=sentences)


async def run_followups(rt: AgentRuntime, *, now: datetime | None = None) -> list[dict[str, Any]]:
    settings = rt.settings.followups
    if not settings.enabled or not settings.days:
        return []
    moment = (now or utcnow()).timestamp()
    outbox = await rt.outreach.outbox()
    sent: dict[tuple[str, int], OutboxRow] = {}
    for row in outbox:
        if row.kind in {"outbound", KIND}:
            sent[(row.domain, row.step)] = row
    pending = {
        (d.domain, d.step)
        for d in await rt.outreach.drafts(status="awaiting_approval")
        if d.kind == KIND
    }
    graph = build_reply_graph(rt)
    results = []
    for (domain, step), first in sorted(sent.items()):
        if step != 1:
            continue
        lead = await rt.gtm.leads.get(domain)
        if lead is None or lead.stage != GtmStage.SENT:
            continue  # any reply, unsubscribe or bounce stops the sequence
        for index, days in enumerate(settings.days, start=2):
            if (domain, index) in sent:
                continue
            if (domain, index) in pending:
                break
            if index > 2 and (domain, index - 1) not in sent:
                break
            if moment < first.sent_at + days * DAY:
                break
            draft_row = await rt.outreach.draft(first.draft_id)
            subject = draft_row.content.subject if draft_row else "Our earlier note"
            used = (
                {i for s in draft_row.content.sentences for i in s.evidence_ids}
                if draft_row
                else set()
            )
            draft = followup_draft(
                index,
                subject,
                rt.settings.sender.name,
                evidence=await rt.gtm.leads.evidence(domain),
                used_ids=used,
                booking_url=rt.settings.booking_url,
                claims=rt.settings.claims,
            )
            config = run_config(rt, thread_id(domain, index, KIND))
            result = await graph.ainvoke(
                {
                    "domain": domain,
                    "step": index,
                    "kind": KIND,
                    "in_reply_to": first.message_id,
                    "draft": draft.model_dump(),
                    "writer": "followup-template",
                },
                config,
            )
            results.append(
                {
                    "domain": domain,
                    "step": index,
                    "status": "awaiting_approval"
                    if result.get("__interrupt__")
                    else result.get("status"),
                    "draft_id": result.get("draft_id"),
                }
            )
            break
    return results
