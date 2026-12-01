"""Deterministic fact check: a draft may only state what its evidence and claims support.

This runs before any model critic and cannot be overridden by one.
"""

import re

from spyne_gtm.outreach.models import DraftContent
from spyne_gtm.sales.evidence import Evidence
from spyne_gtm.sales.sanitize import injection_flags

_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
_URL = re.compile(r"https?://|www\.|\b[a-z0-9-]+\.(?:com|net|org|io|test|example|ai)\b", re.I)
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+")
_PHONE = re.compile(r"\+?\d[\d\s().-]{7,}\d")
MAX_BODY_CHARS = 1200


def _numbers(text: str) -> set[str]:
    return {n.replace(",", "") for n in _NUMBER.findall(text)}


def check_grounding(
    draft: DraftContent,
    evidence: list[Evidence],
    claims: dict[str, str],
    *,
    allowed_urls: tuple[str, ...] = (),
) -> list[str]:
    """Problems found; an empty list means the draft passed.

    ``allowed_urls`` are links added by code (the booking link); nothing else may link out.
    """
    problems: list[str] = []
    by_id = {e.id: e for e in evidence}
    all_text = f"{draft.subject}\n{draft.body}"
    for url in allowed_urls:
        all_text = all_text.replace(url, "")
    # Product names such as "Dealer.com" are not links when they come from the evidence.
    for named in evidence:
        if named.kind in {"platform", "photo_vendor"} and named.value:
            all_text = all_text.replace(named.value, named.value.replace(".", " "))

    # Spyne's name is allowed only when the approved claims are Spyne's own statements.
    brand_approved = any("spyne" in c.casefold() for c in claims.values())
    if "spyne" in all_text.casefold() and not brand_approved:
        problems.append("mentions Spyne; the demo must not use Spyne's name")
    if _URL.search(all_text):
        problems.append("contains a link or web address")
    if _EMAIL.search(all_text):
        problems.append("contains an email address")
    if _PHONE.search(all_text):
        problems.append("contains a phone number")
    if len(draft.body) > MAX_BODY_CHARS:
        problems.append(f"body longer than {MAX_BODY_CHARS} characters")
    if flags := injection_flags(all_text):
        problems.append(f"contains instruction-like text ({flags[0]})")

    for index, sentence in enumerate(draft.sentences, 1):
        label = f"sentence {index}"
        unknown = [i for i in sentence.evidence_ids if i not in by_id]
        if unknown:
            problems.append(f"{label} cites unknown evidence {', '.join(unknown)}")
        if sentence.claim_id is not None and sentence.claim_id not in claims:
            problems.append(f"{label} cites unknown claim {sentence.claim_id}")
        numbers = _numbers(sentence.text)
        if sentence.is_courtesy:
            if numbers or sentence.evidence_ids or sentence.claim_id:
                problems.append(f"{label} is marked as courtesy but states facts")
            continue
        if not sentence.evidence_ids and sentence.claim_id is None:
            problems.append(f"{label} states something without citing evidence or a claim")
            continue
        supported: set[str] = set()
        for evidence_id in sentence.evidence_ids:
            if (item := by_id.get(evidence_id)) is not None:
                supported |= _numbers(f"{item.value} {item.fact}")
        if sentence.claim_id in claims:
            supported |= _numbers(claims[sentence.claim_id])
        if missing := sorted(numbers - supported):
            problems.append(f"{label} has numbers not in its sources: {', '.join(missing)}")

    evidence_numbers = (
        set().union(*(_numbers(f"{e.value} {e.fact}") for e in evidence)) if evidence else set()
    )
    if missing := sorted(_numbers(draft.subject) - evidence_numbers):
        problems.append(f"subject has numbers not in evidence: {', '.join(missing)}")
    return problems
