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

KIND = "followup"
DAY = 86400.0


def followup_draft(step: int, first_subject: str, sender_name: str) -> DraftContent:
    first = sender_name.split()[0]
    subject = first_subject if first_subject.lower().startswith("re:") else f"Re: {first_subject}"
    if step == 2:
        sentences = [
            Sentence(text="Hello,", is_courtesy=True),
            Sentence(
                text="Just following up on my earlier note about your vehicle photos.",
                is_courtesy=True,
            ),
            Sentence(
                text="Typical turnaround is the same day the photos are uploaded.", claim_id="C4"
            ),
            Sentence(text="Would a short call be useful?", is_courtesy=True),
            Sentence(text=f"Best, {first}", is_courtesy=True),
        ]
    else:
        sentences = [
            Sentence(text="Hello,", is_courtesy=True),
            Sentence(text="This is my last note on this.", is_courtesy=True),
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
            draft = followup_draft(index, subject, rt.settings.sender.name)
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
