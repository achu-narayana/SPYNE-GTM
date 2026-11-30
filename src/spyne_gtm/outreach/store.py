"""Tables for drafts, approvals, the outbox, suppression, replies and gate decisions."""

import json
from typing import Any

from sqlalchemy import Boolean, Float, Integer, String, Text, UniqueConstraint, func, select
from sqlalchemy.orm import Mapped, mapped_column

from spyne_gtm.core.models import content_hash, utcnow
from spyne_gtm.core.storage import Base, Database
from spyne_gtm.outreach.models import DraftContent


class DraftRow(Base):
    __tablename__ = "drafts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    domain: Mapped[str] = mapped_column(String(255), index=True)
    step: Mapped[int] = mapped_column(Integer, default=1)
    kind: Mapped[str] = mapped_column(String(16), default="outbound")  # or "reply"
    status: Mapped[str] = mapped_column(String(24), index=True)
    writer: Mapped[str] = mapped_column(String(120))
    content_json: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(String(64))
    grounding_ok: Mapped[bool] = mapped_column(Boolean, default=False)
    grounding_json: Mapped[str] = mapped_column(Text, default="[]")
    critic_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[float] = mapped_column(Float)

    @property
    def content(self) -> DraftContent:
        return DraftContent.model_validate_json(self.content_json)


class ApprovalRow(Base):
    __tablename__ = "approvals"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    draft_id: Mapped[int] = mapped_column(Integer, index=True)
    content_hash: Mapped[str] = mapped_column(String(64))
    #: approved, edited, rejected, auto
    decision: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str] = mapped_column(Text, default="")
    #: True when a rejection was for a factual error (blocks autonomy).
    factual: Mapped[bool] = mapped_column(Boolean, default=False)
    decided_by: Mapped[str] = mapped_column(String(64))
    synthetic: Mapped[bool] = mapped_column(Boolean, default=False)
    decided_at: Mapped[float] = mapped_column(Float, index=True)


class OutboxRow(Base):
    __tablename__ = "outbox"
    __table_args__ = (UniqueConstraint("domain", "step", "kind"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    domain: Mapped[str] = mapped_column(String(255), index=True)
    step: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(16))
    draft_id: Mapped[int] = mapped_column(Integer)
    recipient: Mapped[str] = mapped_column(String(320))
    message_id: Mapped[str] = mapped_column(String(255), unique=True)
    path: Mapped[str] = mapped_column(Text)
    sent_at: Mapped[float] = mapped_column(Float, index=True)
    synthetic: Mapped[bool] = mapped_column(Boolean, default=False)


class SuppressionRow(Base):
    """Addresses or whole domains never to contact. Never purged by retention."""

    __tablename__ = "suppressions"
    value: Mapped[str] = mapped_column(String(320), primary_key=True)
    reason: Mapped[str] = mapped_column(String(64))
    added_at: Mapped[float] = mapped_column(Float)


class ReplyRow(Base):
    __tablename__ = "replies"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    message_id: Mapped[str] = mapped_column(String(255), unique=True)
    domain: Mapped[str | None] = mapped_column(String(255), index=True, nullable=True)
    in_reply_to: Mapped[str | None] = mapped_column(String(255), nullable=True)
    label: Mapped[str] = mapped_column(String(24), index=True)
    decided_by: Mapped[str] = mapped_column(String(64))
    confidence: Mapped[float] = mapped_column(Float)
    #: Redacted text only.
    text: Mapped[str] = mapped_column(Text)
    flags_json: Mapped[str] = mapped_column(Text, default="[]")
    received_at: Mapped[float] = mapped_column(Float, index=True)
    synthetic: Mapped[bool] = mapped_column(Boolean, default=False)


class GateLogRow(Base):
    """Every safety-gate decision. Raw text is never stored here, only a hash."""

    __tablename__ = "gate_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    at: Mapped[float] = mapped_column(Float, index=True)
    draft_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    domain: Mapped[str] = mapped_column(String(255))
    allowed: Mapped[bool] = mapped_column(Boolean)
    check: Mapped[str] = mapped_column(String(32))
    reason: Mapped[str] = mapped_column(Text)
    input_hash: Mapped[str] = mapped_column(String(64))


class SettingRow(Base):
    """Small switches kept in the database: the kill switch and the autonomy level."""

    __tablename__ = "gtm_settings"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[float] = mapped_column(Float)


class OutreachStore:
    def __init__(self, database: Database) -> None:
        self.db = database

    # -- drafts -----------------------------------------------------------

    async def add_draft(
        self,
        domain: str,
        content: DraftContent,
        *,
        writer: str,
        status: str,
        grounding: list[str],
        step: int = 1,
        kind: str = "outbound",
        critic: dict[str, Any] | None = None,
    ) -> DraftRow:
        row = DraftRow(
            domain=domain,
            step=step,
            kind=kind,
            status=status,
            writer=writer,
            content_json=content.model_dump_json(),
            content_hash=content.content_hash,
            grounding_ok=not grounding,
            grounding_json=json.dumps(grounding),
            critic_json=json.dumps(critic) if critic is not None else None,
            created_at=utcnow().timestamp(),
        )
        async with self.db.write() as session:
            session.add(row)
            await session.flush()
        return row

    async def draft(self, draft_id: int) -> DraftRow | None:
        async with self.db.read() as session:
            return await session.get(DraftRow, draft_id)

    async def set_draft_status(self, draft_id: int, status: str) -> None:
        async with self.db.write() as session:
            row = await session.get(DraftRow, draft_id)
            if row is not None:
                row.status = status

    async def drafts(self, *, status: str | None = None) -> list[DraftRow]:
        query = select(DraftRow).order_by(DraftRow.id)
        if status is not None:
            query = query.where(DraftRow.status == status)
        async with self.db.read() as session:
            return list((await session.execute(query)).scalars())

    # -- approvals --------------------------------------------------------

    async def record_decision(
        self,
        draft: DraftRow,
        decision: str,
        *,
        by: str,
        reason: str = "",
        factual: bool = False,
        synthetic: bool = False,
    ) -> None:
        async with self.db.write() as session:
            session.add(
                ApprovalRow(
                    draft_id=draft.id,
                    content_hash=draft.content_hash,
                    decision=decision,
                    reason=reason,
                    factual=factual,
                    decided_by=by,
                    synthetic=synthetic,
                    decided_at=utcnow().timestamp(),
                )
            )

    async def approval_for(self, draft: DraftRow) -> ApprovalRow | None:
        """The latest approving decision bound to this exact content."""
        query = (
            select(ApprovalRow)
            .where(
                ApprovalRow.draft_id == draft.id,
                ApprovalRow.content_hash == draft.content_hash,
                ApprovalRow.decision.in_(("approved", "edited", "auto")),
            )
            .order_by(ApprovalRow.id.desc())
        )
        async with self.db.read() as session:
            return (await session.execute(query)).scalars().first()

    async def decisions(self) -> list[ApprovalRow]:
        async with self.db.read() as session:
            return list((await session.execute(select(ApprovalRow))).scalars())

    # -- suppression ------------------------------------------------------

    async def suppress(self, value: str, reason: str) -> None:
        async with self.db.write() as session:
            await session.merge(
                SuppressionRow(
                    value=value.strip().lower(), reason=reason, added_at=utcnow().timestamp()
                )
            )

    async def is_suppressed(self, address: str) -> str | None:
        address = address.strip().lower()
        domain = address.rpartition("@")[2]
        async with self.db.read() as session:
            for value in (address, domain):
                row = await session.get(SuppressionRow, value)
                if row is not None:
                    return row.reason
        return None

    async def suppressions(self) -> list[SuppressionRow]:
        async with self.db.read() as session:
            return list((await session.execute(select(SuppressionRow))).scalars())

    # -- outbox -----------------------------------------------------------

    async def sent_since(self, since: float, *, domain: str | None = None) -> int:
        query = select(func.count()).select_from(OutboxRow).where(OutboxRow.sent_at >= since)
        if domain is not None:
            query = query.where(OutboxRow.domain == domain)
        async with self.db.read() as session:
            return int((await session.execute(query)).scalar_one())

    async def already_sent(self, domain: str, step: int, kind: str) -> bool:
        query = select(OutboxRow.id).where(
            OutboxRow.domain == domain, OutboxRow.step == step, OutboxRow.kind == kind
        )
        async with self.db.read() as session:
            return (await session.execute(query)).first() is not None

    async def last_sent_at(self) -> float | None:
        async with self.db.read() as session:
            return (await session.execute(select(func.max(OutboxRow.sent_at)))).scalar_one()

    async def outbox(self) -> list[OutboxRow]:
        async with self.db.read() as session:
            return list((await session.execute(select(OutboxRow).order_by(OutboxRow.id))).scalars())

    async def outbox_by_message_id(self, message_id: str) -> OutboxRow | None:
        async with self.db.read() as session:
            query = select(OutboxRow).where(OutboxRow.message_id == message_id)
            return (await session.execute(query)).scalar_one_or_none()

    # -- gate log, settings ----------------------------------------------

    async def log_gate(
        self, draft_id: int | None, domain: str, allowed: bool, check: str, reason: str, text: str
    ) -> None:
        async with self.db.write() as session:
            session.add(
                GateLogRow(
                    at=utcnow().timestamp(),
                    draft_id=draft_id,
                    domain=domain,
                    allowed=allowed,
                    check=check,
                    reason=reason[:500],
                    input_hash=content_hash(text),
                )
            )

    async def gate_log(self) -> list[GateLogRow]:
        async with self.db.read() as session:
            return list(
                (await session.execute(select(GateLogRow).order_by(GateLogRow.id))).scalars()
            )

    async def get_setting(self, key: str) -> str | None:
        async with self.db.read() as session:
            row = await session.get(SettingRow, key)
        return None if row is None else row.value

    async def set_setting(self, key: str, value: str) -> None:
        async with self.db.write() as session:
            await session.merge(SettingRow(key=key, value=value, updated_at=utcnow().timestamp()))
