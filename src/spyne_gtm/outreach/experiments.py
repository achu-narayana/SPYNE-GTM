"""A/B test of first-email subject lines.

Each company always gets the same variant (chosen by a hash of its domain). Results count
positive replies (interested or question) per email sent. A winner is kept only when every
variant has enough sends and the best leads by at least ``min_lift``. Small samples prove
nothing, and the status says so.
"""

from dataclasses import dataclass, field

from sqlalchemy import Float, String, select
from sqlalchemy.orm import Mapped, mapped_column

from spyne_gtm.core.models import content_hash, utcnow
from spyne_gtm.core.storage import Base
from spyne_gtm.outreach.settings import SubjectTest
from spyne_gtm.outreach.store import OutboxRow, OutreachStore, ReplyRow

EXPERIMENT = "subject_lines"
WINNER_SETTING = "experiment.subject_lines.winner"
POSITIVE = {"interested", "question"}


class AssignmentRow(Base):
    __tablename__ = "experiment_assignments"
    domain: Mapped[str] = mapped_column(String(255), primary_key=True)
    experiment: Mapped[str] = mapped_column(String(64), primary_key=True)
    variant: Mapped[str] = mapped_column(String(16))
    assigned_at: Mapped[float] = mapped_column(Float)


@dataclass(frozen=True)
class VariantStats:
    variant: str
    subject: str
    sent: int
    positive: int

    @property
    def rate(self) -> float:
        return self.positive / self.sent if self.sent else 0.0


@dataclass
class TestStatus:
    variants: list[VariantStats]
    winner: str | None
    ready: bool
    reason: str
    notes: list[str] = field(default_factory=list)


class SubjectExperiment:
    def __init__(self, test: SubjectTest, store: OutreachStore) -> None:
        self.test = test
        self.store = store

    async def subject_for(self, domain: str) -> tuple[str, str] | None:
        """(variant id, subject) for this company, or None when the test is off."""
        if not self.test.enabled or not self.test.variants:
            return None
        variants = sorted(self.test.variants)
        winner = await self.store.get_setting(WINNER_SETTING)
        async with self.store.db.write() as session:
            row = await session.get(AssignmentRow, (domain, EXPERIMENT))
            if row is None:
                chosen = (
                    winner
                    if winner in self.test.variants
                    else variants[int(content_hash(domain)[:8], 16) % len(variants)]
                )
                row = AssignmentRow(
                    domain=domain,
                    experiment=EXPERIMENT,
                    variant=chosen,
                    assigned_at=utcnow().timestamp(),
                )
                session.add(row)
            variant = row.variant
        return variant, self.test.variants[variant]

    async def status(self) -> TestStatus:
        async with self.store.db.read() as session:
            assigned = {
                r.domain: r.variant
                for r in (
                    await session.execute(
                        select(AssignmentRow).where(AssignmentRow.experiment == EXPERIMENT)
                    )
                ).scalars()
            }
            sent = [
                r.domain
                for r in (
                    await session.execute(
                        select(OutboxRow).where(OutboxRow.kind == "outbound", OutboxRow.step == 1)
                    )
                ).scalars()
            ]
            positive = {
                r.domain
                for r in (await session.execute(select(ReplyRow))).scalars()
                if r.label in POSITIVE and r.domain
            }
        stats = []
        for variant, subject in sorted(self.test.variants.items()):
            domains = [d for d in sent if assigned.get(d) == variant]
            stats.append(
                VariantStats(variant, subject, len(domains), sum(d in positive for d in domains))
            )
        winner = await self.store.get_setting(WINNER_SETTING)
        ready, reason = self._decide(stats)
        return TestStatus(
            stats,
            winner,
            ready,
            reason,
            ["Synthetic replies are not evidence of what real dealers prefer."],
        )

    def _decide(self, stats: list[VariantStats]) -> tuple[bool, str]:
        short = [s.variant for s in stats if s.sent < self.test.min_sends_per_variant]
        if short:
            return False, (
                f"needs {self.test.min_sends_per_variant} sends per variant "
                f"({', '.join(short)} short)"
            )
        ranked = sorted(stats, key=lambda s: s.rate, reverse=True)
        lift = ranked[0].rate - ranked[1].rate if len(ranked) > 1 else 0.0
        if lift < self.test.min_lift:
            return False, f"lead of {lift:.1%} is below {self.test.min_lift:.0%}"
        return True, f"{ranked[0].variant} leads by {lift:.1%}"

    async def promote(self) -> TestStatus:
        """Keep the leading variant for all new companies, if the data allows it."""
        status = await self.status()
        if status.ready:
            best = max(status.variants, key=lambda s: s.rate)
            await self.store.set_setting(WINNER_SETTING, best.variant)
            status.winner = best.variant
        return status
