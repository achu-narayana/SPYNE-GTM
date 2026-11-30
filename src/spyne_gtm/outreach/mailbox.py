"""Reads replies to our own test emails from a real mailbox (IMAP, read-only).

Only messages that answer an email this system sent are copied: those whose In-Reply-To or
References contains one of our Message-IDs, or whose subject carries our ``[TEST to ...]``
tag. The mailbox is opened read-only, so nothing is marked as read, moved or deleted.
"""

import asyncio
import contextlib
import imaplib
import re
from collections.abc import Callable
from email import message_from_bytes, policy
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from spyne_gtm.core.models import content_hash
from spyne_gtm.outreach.transport import TEST_TAG

MAX_MESSAGES = 200


def _matches(message: EmailMessage, our_ids: set[str]) -> bool:
    refs = f"{message.get('In-Reply-To', '')} {message.get('References', '')}"
    if any(mid in refs for mid in our_ids):
        return True
    return TEST_TAG in str(message.get("Subject", ""))


def fetch_replies(
    *,
    host: str,
    user: str,
    password: str,
    our_message_ids: set[str],
    folder: Path,
    since_days: int = 14,
    folders: tuple[str, ...] = ("INBOX", '"[Gmail]/All Mail"'),
    connect: Callable[[str], Any] | None = None,
) -> list[Path]:
    """Copy matching replies into ``folder`` as .eml files. Blocking; run in a thread."""
    from datetime import UTC, datetime, timedelta

    folder.mkdir(parents=True, exist_ok=True)
    client = (connect or (lambda h: imaplib.IMAP4_SSL(h, timeout=30)))(host)
    saved: list[Path] = []
    try:
        client.login(user, password)
        since = (datetime.now(UTC) - timedelta(days=since_days)).strftime("%d-%b-%Y")
        # Mail sent to yourself skips the Gmail inbox, so All Mail is searched too.
        for mailbox in folders:
            selected = client.select(mailbox, readonly=True)
            if isinstance(selected, tuple) and selected[0] != "OK":
                continue
            status, data = client.search(None, "SINCE", since, "SUBJECT", '"Re:"')
            if status != "OK":
                continue
            for number in (data[0] or b"").split()[-MAX_MESSAGES:]:
                status, parts = client.fetch(number.decode(), "(BODY.PEEK[])")
                raw = next((p[1] for p in parts if isinstance(p, tuple)), None)
                if status != "OK" or not isinstance(raw, bytes):
                    continue
                message = message_from_bytes(raw, policy=policy.default)
                if not isinstance(message, EmailMessage) or not _matches(message, our_message_ids):
                    continue
                mid = str(message.get("Message-ID", "")) or content_hash(raw.decode("latin-1"))
                path = folder / f"mail-{content_hash(mid)[:16]}.eml"
                if not path.exists():
                    path.write_bytes(raw)
                    saved.append(path)
    finally:
        with contextlib.suppress(imaplib.IMAP4.error, OSError):
            client.logout()
    return saved


async def fetch_replies_async(**kwargs: object) -> list[Path]:
    return await asyncio.to_thread(fetch_replies, **kwargs)  # type: ignore[arg-type]


TEST_SUBJECT = re.compile(r"\[TEST to ([^\]\s]+@([^\]\s]+))\]", re.IGNORECASE)


def intended_domain(subject: str) -> str | None:
    """The lead's domain from a reply to a test email, e.g. 'Re: [TEST to sales@x.test] ...'."""
    match = TEST_SUBJECT.search(subject)
    return match.group(2).lower() if match else None
