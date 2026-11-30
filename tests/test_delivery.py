"""Test-inbox delivery (SMTP) and reading replies back (IMAP). Fake servers only."""

import asyncio
import imaplib
import smtplib
from collections.abc import AsyncIterator
from email import message_from_bytes, policy
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr
from sqlalchemy import select

from spyne_gtm.agents.campaign import decide, ingest_inbox, run_campaign
from spyne_gtm.agents.runtime import AgentRuntime, agent_runtime, make_delivery
from spyne_gtm.core.config import AppConfig, load_config
from spyne_gtm.outreach.mailbox import fetch_replies, intended_domain
from spyne_gtm.outreach.transport import DeliveryRow, FileOnly, SmtpTestDelivery

PROJECT = Path(__file__).resolve().parents[1]
INBOX = "me@example.com"
USER = "sender@example.com"


@pytest.fixture
def isolated(config_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AppConfig:
    monkeypatch.setenv("GTM_DATABASE_URL", f"sqlite+aiosqlite:///{(tmp_path / 'g.db').as_posix()}")
    monkeypatch.setenv("GTM_OUTBOX_DIR", str(tmp_path / "outbox"))
    monkeypatch.setenv("GTM_KILL_FILE", str(tmp_path / "KILL"))
    return load_config(config_dir)


@pytest.fixture
async def rt(isolated: AppConfig) -> AsyncIterator[AgentRuntime]:
    async with agent_runtime(isolated, model_mode="fake", local_crm=True) as runtime:
        await runtime.gtm.leads.load(PROJECT / "data_synthetic" / "leads.jsonl")
        await runtime.gtm.leads.score_all(runtime.gtm.rules)
        yield runtime


def test_delivery_mode_selection(isolated: AppConfig) -> None:
    assert isinstance(make_delivery(isolated), FileOnly)
    isolated.secrets.delivery_mode = "smtp_test"
    with pytest.raises(ValueError, match="GTM_TEST_INBOX"):
        make_delivery(isolated)
    isolated.secrets.smtp_user = USER
    isolated.secrets.smtp_password = SecretStr("app-password")
    isolated.secrets.test_inbox = f" {INBOX} , other@example.com"
    delivery = make_delivery(isolated)
    assert isinstance(delivery, SmtpTestDelivery)
    assert delivery.test_inboxes == [INBOX, "other@example.com"]
    with pytest.raises(ValueError, match="at least one address"):
        SmtpTestDelivery(host="h", port=587, user=USER, password="p", test_inboxes=["", "nope"])


async def test_approved_email_goes_to_the_test_inbox_only(rt: AgentRuntime) -> None:
    sent: list[EmailMessage] = []
    rt.gate.delivery = SmtpTestDelivery(
        host="smtp.invalid",
        port=587,
        user=USER,
        password="p",
        test_inboxes=[INBOX],
        send=sent.append,
    )
    (run,) = await run_campaign(rt, tiers=("A",), limit=1)
    assert run.draft_id is not None
    result = await decide(rt, run.draft_id, {"decision": "approved", "by": "t"})
    assert result.status == "sent"
    assert "delivered to the test inbox" in result.detail
    (message,) = sent
    assert message["To"] == INBOX
    assert USER in message["From"]
    assert message["Subject"].startswith(f"[TEST to sales@{run.domain}]")
    assert message["X-GTM-Intended-Recipient"] == f"sales@{run.domain}"
    assert "unsubscribe" in message.get_content().lower()
    (outbox,) = await rt.outreach.outbox()
    assert message["Message-ID"] == outbox.message_id  # replies thread back to it
    eml = await asyncio.to_thread(Path(outbox.path).read_bytes)
    assert b"To: sales@" in eml  # the file keeps the lead's own address
    async with rt.outreach.db.read() as session:
        (row,) = (await session.execute(select(DeliveryRow))).scalars()
    assert (row.ok, row.delivered_to, row.transport) == (True, INBOX, "smtp_test")


async def test_smtp_failure_is_recorded_not_hidden(rt: AgentRuntime) -> None:
    def broken(_message: EmailMessage) -> None:
        raise smtplib.SMTPAuthenticationError(535, b"bad credentials")

    rt.gate.delivery = SmtpTestDelivery(
        host="h", port=587, user=USER, password="p", test_inboxes=[INBOX], send=broken
    )
    (run,) = await run_campaign(rt, tiers=("A",), limit=1)
    assert run.draft_id is not None
    result = await decide(rt, run.draft_id, {"decision": "approved", "by": "t"})
    assert "SMTP failed: SMTPAuthenticationError" in result.detail
    async with rt.outreach.db.read() as session:
        (row,) = (await session.execute(select(DeliveryRow))).scalars()
    assert not row.ok
    assert "bad credentials" not in row.error  # server text is not stored


async def test_real_dealers_are_still_refused_before_delivery(rt: AgentRuntime) -> None:
    sent: list[EmailMessage] = []
    rt.gate.delivery = SmtpTestDelivery(
        host="h", port=587, user=USER, password="p", test_inboxes=[INBOX], send=sent.append
    )
    from spyne_gtm.core.models import Company

    real = Company.model_validate(
        {
            **(await rt.gtm.storage.get_company("sunrise-motors.test")).model_dump(),  # type: ignore[union-attr]
            "domain": "realdealer.com",
            "emails": ["sales@realdealer.com"],
        }
    )
    row = await rt.outreach.add_draft(
        "realdealer.com",
        (await rt.outreach.drafts())[0].content if await rt.outreach.drafts() else _draft(),
        writer="t",
        status="approved",
        grounding=[],
    )
    await rt.outreach.record_decision(row, "approved", by="t")
    result = await rt.gate.send(row, real)
    assert result.check == "demo_domain"
    assert sent == []


def _draft() -> Any:
    from spyne_gtm.outreach.models import DraftContent, Sentence

    return DraftContent(
        subject="Hello there",
        sentences=[
            Sentence(text="Hello,", is_courtesy=True),
            Sentence(text="Thanks.", is_courtesy=True),
        ],
    )


class FakeImap:
    def __init__(self, messages: list[bytes]) -> None:
        self.messages = messages
        self.readonly: bool | None = None
        self.logged_in = False

    def login(self, user: str, password: str) -> None:
        self.logged_in = True

    def select(self, mailbox: str, readonly: bool = False) -> None:
        self.readonly = readonly

    def search(self, charset: Any, *criteria: str) -> tuple[str, list[bytes]]:
        return "OK", [b" ".join(str(i + 1).encode() for i in range(len(self.messages)))]

    def fetch(self, number: str, parts: str) -> tuple[str, list[Any]]:
        assert "PEEK" in parts  # never marks mail as read
        return "OK", [(b"1 (BODY[] {1}", self.messages[int(number) - 1]), b")"]

    def logout(self) -> None:
        pass


def mail(subject: str, *, in_reply_to: str = "", body: str = "Sounds good, send pricing.") -> bytes:
    message = EmailMessage()
    message["From"] = INBOX
    message["To"] = USER
    message["Subject"] = subject
    message["Message-ID"] = f"<{abs(hash(subject + in_reply_to))}@mail.example>"
    if in_reply_to:
        message["In-Reply-To"] = in_reply_to
    message.set_content(body)
    return bytes(message)


def test_fetch_only_our_replies(tmp_path: Path) -> None:
    fake = FakeImap(
        [
            mail("Re: something else"),
            mail("Re: hello", in_reply_to="<ours@northwind-imaging.example>"),
            mail("Re: [TEST to sales@sunrise-motors.test] An idea for your vehicle photos"),
        ]
    )
    saved = fetch_replies(
        host="imap.invalid",
        user=USER,
        password="p",
        our_message_ids={"<ours@northwind-imaging.example>"},
        folder=tmp_path / "inbox",
        connect=lambda _h: fake,
    )
    assert len(saved) == 2
    assert fake.readonly is True
    again = fetch_replies(
        host="imap.invalid",
        user=USER,
        password="p",
        our_message_ids=set(),
        folder=tmp_path / "inbox",
        connect=lambda _h: fake,
    )
    assert again == []  # already saved
    assert isinstance(imaplib.IMAP4, type)


def test_intended_domain_from_subject() -> None:
    assert intended_domain("Re: [TEST to sales@sunrise-motors.test] Hi") == "sunrise-motors.test"
    assert intended_domain("Re: Hi") is None


async def test_reply_from_own_inbox_maps_to_the_lead(rt: AgentRuntime, tmp_path: Path) -> None:
    (run,) = await run_campaign(rt, tiers=("A",), limit=1)
    assert run.draft_id is not None
    await decide(rt, run.draft_id, {"decision": "approved", "by": "t"})
    folder = tmp_path / "inbox"
    folder.mkdir()
    reply = mail(f"Re: [TEST to sales@{run.domain}] An idea for your vehicle photos")
    (folder / "r.eml").write_bytes(reply)
    (result,) = await ingest_inbox(rt, folder, synthetic=False)
    assert result["domain"] == run.domain
    assert result["label"] == "interested"
    parsed = message_from_bytes(reply, policy=policy.default)
    assert parsed["From"] == INBOX
