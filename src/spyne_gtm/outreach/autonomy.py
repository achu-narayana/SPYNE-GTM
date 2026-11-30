"""Earned autonomy: auto-send is unlocked only by measured quality, and locks itself on a breach.

Level 0: a person approves every draft. Level 1: top-tier drafts that passed the fact check
and the critic may be sent without a person, except a sample that still goes to review.
"""

from dataclasses import dataclass, field

from sqlalchemy import func, select

from spyne_gtm.core.models import content_hash
from spyne_gtm.outreach.settings import AutonomyRules
from spyne_gtm.outreach.store import ApprovalRow, OutboxRow, OutreachStore, ReplyRow

LEVEL_SETTING = "autonomy_level"
EVAL_SETTING = "last_eval_passed"


@dataclass(frozen=True)
class AutonomyStatus:
    level: int
    eligible: bool
    reasons: list[str] = field(default_factory=list)
    stats: dict[str, float] = field(default_factory=dict)


class Autonomy:
    def __init__(
        self, rules: AutonomyRules, store: OutreachStore, *, count_synthetic: bool
    ) -> None:
        self.rules = rules
        self.store = store
        #: The demo may count labelled synthetic history; a real run must not.
        self.count_synthetic = count_synthetic

    async def stats(self) -> dict[str, float]:
        async with self.store.db.read() as session:
            approvals = list(
                (
                    await session.execute(select(ApprovalRow).where(ApprovalRow.decision != "auto"))
                ).scalars()
            )
            sent_query = select(func.count()).select_from(OutboxRow)
            reply_query = select(ReplyRow.label, func.count()).group_by(ReplyRow.label)
            if not self.count_synthetic:
                sent_query = sent_query.where(OutboxRow.synthetic.is_(False))
                reply_query = reply_query.where(ReplyRow.synthetic.is_(False))
            sent = int((await session.execute(sent_query)).scalar_one())
            replies = {label: count for label, count in (await session.execute(reply_query)).all()}
        if not self.count_synthetic:
            approvals = [a for a in approvals if not a.synthetic]
        decisions = len(approvals)
        unedited = sum(a.decision == "approved" for a in approvals)
        return {
            "decisions": decisions,
            "unedited_approval_rate": unedited / decisions if decisions else 0.0,
            "factual_rejections": sum(a.factual for a in approvals),
            "sent": sent,
            "bounce_rate": replies.get("bounce", 0) / sent if sent else 0.0,
            "unsubscribe_rate": replies.get("unsubscribe", 0) / sent if sent else 0.0,
        }

    async def status(self) -> AutonomyStatus:
        stats = await self.stats()
        rules = self.rules
        reasons = []
        if stats["decisions"] < rules.min_decisions:
            reasons.append(f"{stats['decisions']:.0f} of {rules.min_decisions} human decisions")
        if stats["unedited_approval_rate"] < rules.min_unedited_approval_rate:
            reasons.append(
                f"unedited approval rate {stats['unedited_approval_rate']:.0%} "
                f"is below {rules.min_unedited_approval_rate:.0%}"
            )
        if stats["factual_rejections"] > rules.max_factual_rejections:
            reasons.append(f"{stats['factual_rejections']:.0f} drafts rejected for factual errors")
        if stats["bounce_rate"] > rules.max_bounce_rate:
            reasons.append(f"bounce rate {stats['bounce_rate']:.1%} is above the limit")
        if stats["unsubscribe_rate"] > rules.max_unsubscribe_rate:
            reasons.append(f"unsubscribe rate {stats['unsubscribe_rate']:.1%} is above the limit")
        if await self.store.get_setting(EVAL_SETTING) != "yes":
            reasons.append("the last eval run did not pass (run gtm eval run)")
        level = int(await self.store.get_setting(LEVEL_SETTING) or 0)
        return AutonomyStatus(level=level, eligible=not reasons, reasons=reasons, stats=stats)

    async def unlock(self) -> AutonomyStatus:
        status = await self.status()
        if status.eligible:
            await self.store.set_setting(LEVEL_SETTING, "1")
            return AutonomyStatus(1, True, [], status.stats)
        return status

    async def lock(self) -> None:
        await self.store.set_setting(LEVEL_SETTING, "0")

    async def enforce(self) -> AutonomyStatus:
        """Drop back to level 0 as soon as the numbers no longer qualify."""
        status = await self.status()
        if status.level > 0 and not status.eligible:
            await self.lock()
            return AutonomyStatus(0, False, status.reasons, status.stats)
        return status

    async def may_auto_send(
        self, *, tier: str, grounding_ok: bool, critic_verdict: str, draft_hash: str
    ) -> bool:
        status = await self.enforce()
        if status.level < 1 or not grounding_ok or critic_verdict != "pass":
            return False
        if tier not in self.rules.tiers:
            return False
        # A fixed share still goes to a person, chosen by hash so it is repeatable.
        bucket = int(content_hash(draft_hash)[:8], 16) / 0xFFFFFFFF
        return bucket >= self.rules.sample_review_rate
