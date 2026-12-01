"""Turns an approved draft into an email with the CAN-SPAM elements added by code."""

from email.message import EmailMessage
from email.utils import format_datetime, formataddr, make_msgid

from spyne_gtm.core.models import utcnow
from spyne_gtm.outreach.models import DraftContent
from spyne_gtm.outreach.settings import Sender

DEMO_HEADER = "X-GTM-Demo"


def footer(sender: Sender) -> str:
    return (
        "--\n"
        f"{sender.name}, {sender.company}\n"
        f"{sender.postal_address}\n"
        "This is a commercial message (advertisement). "
        'To stop receiving these emails, reply "unsubscribe" or write to '
        f"{sender.unsubscribe_address}." + (f"\n{sender.disclaimer}" if sender.disclaimer else "")
    )


def compose(
    content: DraftContent,
    sender: Sender,
    recipient: str,
    *,
    in_reply_to: str | None = None,
    subject_prefix: str = "",
) -> EmailMessage:
    message = EmailMessage()
    message["From"] = formataddr((f"{sender.name} ({sender.company})", sender.address))
    message["To"] = recipient
    message["Subject"] = f"{subject_prefix}{content.subject}"
    message["Date"] = format_datetime(utcnow())
    message["Message-ID"] = make_msgid(domain=sender.address.rpartition("@")[2])
    message["List-Unsubscribe"] = f"<mailto:{sender.unsubscribe_address}?subject=unsubscribe>"
    message[DEMO_HEADER] = "synthetic demo message; not sent"
    if in_reply_to:
        message["In-Reply-To"] = in_reply_to
        message["References"] = in_reply_to
    message.set_content(f"{content.body}\n\n{footer(sender)}\n")
    return message


def verify_message(message: EmailMessage, sender: Sender) -> list[str]:
    """CAN-SPAM elements a message must carry before it may be written."""
    problems = []
    body = message.get_content()
    if sender.address not in str(message["From"]):
        problems.append("From is not the configured sender")
    if "List-Unsubscribe" not in message:
        problems.append("missing List-Unsubscribe header")
    for needed, name in (
        (sender.postal_address, "postal address"),
        ("advertisement", "advertisement notice"),
        (sender.unsubscribe_address, "opt-out address"),
    ):
        if needed not in body:
            problems.append(f"footer missing {name}")
    if "spyne" in message.as_string().casefold() and not sender.brand_preview:
        problems.append("message mentions Spyne")
    if sender.brand_preview and sender.disclaimer not in body:
        problems.append("footer missing the demo disclaimer")
    return problems
