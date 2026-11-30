"""The safety gate: the only code path that writes an email.

Checks run in a fixed order and fail closed. Each decision is logged with a hash of the
draft, never its text. There is no SMTP transport in this build: an allowed message is
written as an ``.eml`` file.
"""

from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from sqlalchemy.exc import IntegrityError

from spyne_gtm.core.compliance import ComplianceGuard
from spyne_gtm.core.models import Company, utcnow
from spyne_gtm.core.urls import domain_matches
from spyne_gtm.outreach.compose import compose, verify_message
from spyne_gtm.outreach.settings import GtmSettings
from spyne_gtm.outreach.store import DraftRow, OutboxRow, OutreachStore
from spyne_gtm.outreach.transport import Delivery, FileOnly, record_delivery
from spyne_gtm.sales.demo import is_reserved_domain

KILL_SETTING = "kill_switch"


@dataclass(frozen=True)
class GateResult:
    allowed: bool
    check: str
    reason: str
    path: Path | None = None
    recipient: str | None = None


def choose_recipient(company: Company, guard: ComplianceGuard) -> str | None:
    """The company's own general mailbox, chosen by code. Never a personal address."""
    for email in company.emails:
        address = email.strip().lower()
        domain = address.rpartition("@")[2]
        if (
            guard.is_generic_email(address)
            and is_reserved_domain(domain)
            and domain_matches(domain, company.domain)
        ):
            return address
    return None


class SafetyGate:
    def __init__(
        self,
        settings: GtmSettings,
        store: OutreachStore,
        guard: ComplianceGuard,
        delivery: Delivery | None = None,
    ) -> None:
        self.settings = settings
        self.store = store
        self.guard = guard
        self.delivery: Delivery = delivery or FileOnly()

    async def killed(self) -> str | None:
        if self.settings.kill_file.exists():
            return f"kill file present: {self.settings.kill_file.name}"
        if await self.store.get_setting(KILL_SETTING) == "on":
            return "kill switch is on"
        return None

    async def send(
        self,
        draft: DraftRow,
        company: Company,
        *,
        in_reply_to: str | None = None,
        synthetic: bool = True,
    ) -> GateResult:
        result = await self._check_and_write(draft, company, in_reply_to, synthetic)
        await self.store.log_gate(
            draft.id, draft.domain, result.allowed, result.check, result.reason, draft.content_json
        )
        if result.allowed:
            await self.store.set_draft_status(draft.id, "sent")
        return result

    async def _check_and_write(
        self, draft: DraftRow, company: Company, in_reply_to: str | None, synthetic: bool
    ) -> GateResult:
        def refuse(check: str, reason: str) -> GateResult:
            return GateResult(False, check, reason)

        if reason := await self.killed():
            return refuse("kill_switch", reason)
        if company.domain != draft.domain:
            return refuse("recipient", "draft and company do not match")
        if not is_reserved_domain(company.domain):
            return refuse("demo_domain", f"{company.domain} is not a reserved test domain")
        recipient = choose_recipient(company, self.guard)
        if recipient is None:
            return refuse("recipient", "no general mailbox on the company's own test domain")
        if reason := await self.store.is_suppressed(recipient):
            return refuse("suppression", f"recipient suppressed ({reason})")
        if self.guard.do_not_contact.is_listed(
            domain=company.domain, name=company.name, email=recipient
        ):
            return refuse("suppression", "company is on the do-not-contact list")

        current = await self.store.draft(draft.id)
        if current is None or current.content_hash != draft.content_hash:
            return refuse("approval", "draft changed since it was loaded")
        if current.content.content_hash != current.content_hash:
            return refuse("approval", "stored draft does not match its hash")
        if await self.store.approval_for(current) is None:
            return refuse("approval", "no approval for this exact draft")
        if await self.store.already_sent(current.domain, current.step, current.kind):
            return refuse("idempotency", "this lead and step were already sent")
        if not current.grounding_ok:
            return refuse("grounding", "draft did not pass the fact check")

        message = compose(current.content, self.settings.sender, recipient, in_reply_to=in_reply_to)
        if problems := verify_message(message, self.settings.sender):
            return refuse("can_spam", "; ".join(problems))

        now = utcnow().timestamp()
        limits = self.settings.limits
        if await self.store.sent_since(now - 86400) >= limits.per_day:
            return refuse("limit", f"daily limit of {limits.per_day} reached")
        if current.kind == "outbound" and current.step == 1:
            window = timedelta(days=limits.per_domain_days).total_seconds()
            if await self.store.sent_since(now - window, domain=company.domain):
                return refuse("limit", f"already emailed within {limits.per_domain_days} days")
        last = await self.store.last_sent_at()
        if limits.min_gap_seconds and last is not None and now - last < limits.min_gap_seconds:
            return refuse("limit", "minimum gap between emails not reached")

        # Last look at the kill switch, then claim the send before writing the file.
        if reason := await self.killed():
            return refuse("kill_switch", reason)
        day = utcnow().strftime("%Y%m%d")
        path = (
            self.settings.outbox_dir / day / f"{company.domain}-{current.kind}-{current.step}.eml"
        )
        try:
            async with self.store.db.write() as session:
                session.add(
                    OutboxRow(
                        domain=company.domain,
                        step=current.step,
                        kind=current.kind,
                        draft_id=current.id,
                        recipient=recipient,
                        message_id=str(message["Message-ID"]),
                        path=str(path),
                        sent_at=now,
                        synthetic=synthetic,
                    )
                )
        except IntegrityError:
            return refuse("idempotency", "this lead and step were already sent")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(bytes(message))
        delivery = await self.delivery.deliver(message, recipient)
        await record_delivery(self.store.db, str(message["Message-ID"]), recipient, delivery)
        reason = "written to outbox"
        if delivery.transport != "file":
            reason += f"; {delivery.detail}"
        return GateResult(True, "sent", reason, path=path, recipient=recipient)
