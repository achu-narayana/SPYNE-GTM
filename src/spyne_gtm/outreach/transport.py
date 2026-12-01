"""Delivery after the safety gate has written an email.

``file`` (default): nothing leaves the machine; the .eml in the outbox is the result.
``smtp_test``: the email is also sent through SMTP (e.g. Gmail with an app password), but
only to addresses listed in ``GTM_TEST_INBOX``. The To header is rewritten to that test
address, the subject is marked ``[TEST to <original recipient>]``, and the original
recipient is kept in ``X-GTM-Intended-Recipient``. There is no mode that delivers to the
lead's own address.
"""

import asyncio
import smtplib
import ssl
from collections.abc import Callable
from dataclasses import dataclass
from email import message_from_bytes, policy
from email.message import EmailMessage
from email.utils import formataddr, getaddresses, parseaddr
from typing import Protocol

from sqlalchemy import Boolean, Float, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from spyne_gtm.core.models import utcnow
from spyne_gtm.core.storage import Base, Database

TEST_TAG = "[TEST to "


class DeliveryRow(Base):
    __tablename__ = "deliveries"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    message_id: Mapped[str] = mapped_column(String(255), index=True)
    transport: Mapped[str] = mapped_column(String(32))
    delivered_to: Mapped[str] = mapped_column(String(320))
    intended: Mapped[str] = mapped_column(String(320))
    ok: Mapped[bool] = mapped_column(Boolean)
    error: Mapped[str] = mapped_column(Text, default="")
    at: Mapped[float] = mapped_column(Float)


@dataclass(frozen=True)
class DeliveryResult:
    transport: str
    delivered: bool
    detail: str
    delivered_to: str = ""


class Delivery(Protocol):
    name: str

    async def deliver(self, message: EmailMessage, intended: str) -> DeliveryResult: ...


class FileOnly:
    name = "file"

    async def deliver(self, message: EmailMessage, intended: str) -> DeliveryResult:
        return DeliveryResult(self.name, False, "written to the outbox only (delivery mode: file)")


SendFunction = Callable[[EmailMessage], None]


class SmtpTestDelivery:
    """Real SMTP delivery, restricted by code to an allowlist of test inboxes."""

    name = "smtp_test"

    def __init__(
        self,
        *,
        host: str,
        port: int,
        user: str,
        password: str,
        test_inboxes: list[str],
        send: SendFunction | None = None,
    ) -> None:
        cleaned = [a.strip().lower() for a in test_inboxes if "@" in a]
        if not cleaned:
            raise ValueError("smtp_test delivery needs at least one address in GTM_TEST_INBOX")
        self.host, self.port, self.user = host, port, user
        self._password = password
        self.test_inboxes = cleaned
        self._send = send or self._smtp_send

    def test_copy(self, message: EmailMessage, intended: str) -> EmailMessage:
        """The message as delivered: same content, addressed to the test inbox."""
        copy = message_from_bytes(bytes(message), policy=policy.default)
        if not isinstance(copy, EmailMessage):
            raise TypeError("could not copy the message")
        display = parseaddr(str(message["From"]))[0] or "GTM demo"
        for header in ("To", "From", "Reply-To", "Subject"):
            del copy[header]
        copy["From"] = formataddr((display, self.user))  # SMTP providers require their own sender
        copy["To"] = ", ".join(self.test_inboxes)
        copy["Reply-To"] = self.user
        copy["Subject"] = f"{TEST_TAG}{intended}] {message['Subject']}"
        copy["X-GTM-Intended-Recipient"] = intended
        return copy

    async def deliver(self, message: EmailMessage, intended: str) -> DeliveryResult:
        copy = self.test_copy(message, intended)
        addresses = [a.lower() for _, a in getaddresses([str(copy["To"])])]
        to = ", ".join(addresses)
        if not addresses or any(a not in self.test_inboxes for a in addresses):
            # defence in depth; test_copy always uses the list
            return DeliveryResult(self.name, False, "recipient is not an allowed test inbox")
        try:
            await asyncio.to_thread(self._send, copy)
        except (smtplib.SMTPException, OSError) as exc:
            return DeliveryResult(self.name, False, f"SMTP failed: {type(exc).__name__}", to)
        return DeliveryResult(self.name, True, "delivered to the test inboxes", to)

    def _smtp_send(self, message: EmailMessage) -> None:
        context = ssl.create_default_context()
        with smtplib.SMTP(self.host, self.port, timeout=30) as smtp:
            smtp.starttls(context=context)
            smtp.login(self.user, self._password)
            smtp.send_message(message)


async def record_delivery(
    db: Database, message_id: str, intended: str, result: DeliveryResult
) -> None:
    async with db.write() as session:
        session.add(
            DeliveryRow(
                message_id=message_id,
                transport=result.transport,
                delivered_to=result.delivered_to,
                intended=intended,
                ok=result.delivered,
                error="" if result.delivered else result.detail,
                at=utcnow().timestamp(),
            )
        )
