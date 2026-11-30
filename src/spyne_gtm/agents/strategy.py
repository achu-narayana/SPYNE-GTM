"""Which outreach strategy an email follows, chosen by code from the dealer's evidence.

Outbound (the first email) uses a trigger-based playbook: open on something specific that is
true about this dealer, say in plain words why it matters (problem, agitate, solve, without
statistics we cannot source), offer the fix with an approved claim, and close with a
value-first offer instead of asking for a meeting.

Inbound tactics are used inside the sequence: a free sample of their own listing (a lead
magnet), a useful checklist on day 3 (content that nurtures), and a self-serve booking link on
the last touch (the prospect chooses when). Replies marked interested get the booking link.

The choice is deterministic so a person can see and audit why an email says what it says.
"""

from dataclasses import asdict, dataclass, field
from typing import Any

from spyne_gtm.sales.evidence import Evidence

#: Approved offers in config/gtm.yaml.
FREE_SAMPLE = "C6"
CHECKLIST = "C7"
LOW_PHOTO_COUNT = 20
SOFT_WIDTH = 1000


@dataclass(frozen=True)
class Playbook:
    key: str
    name: str
    motion: str  # "outbound" or "inbound"
    framework: str
    why: str
    #: Evidence the email must open with.
    opener_ids: list[str] = field(default_factory=list)
    #: Claims that fit this playbook, best first.
    value_claims: list[str] = field(default_factory=list)
    cta_claim: str | None = FREE_SAMPLE
    cta: str = "Offer the free sample (cite its claim), then ask one short yes-or-no question."

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _first(evidence: list[Evidence], kind: str) -> Evidence | None:
    return next((e for e in evidence if e.kind == kind), None)


def _number(value: str) -> float | None:
    try:
        return float(value)
    except ValueError:
        return None


def choose_playbook(evidence: list[Evidence]) -> Playbook:
    """The first email's strategy, from the strongest trigger in the evidence."""
    usable = [e for e in evidence if not e.flags]
    hiring = _first(usable, "hiring")
    if hiring is not None:
        return Playbook(
            key="trigger_hiring",
            name="Trigger: hiring post",
            motion="outbound",
            framework="Trigger, relevance, value, value-first offer",
            why=f"They are hiring ({hiring.value[:80]}), a sign that photo and listing work is "
            "growing; the email offers a way to scale it.",
            opener_ids=[hiring.id],
            value_claims=["C1", "C4"],
        )
    expansion = _first(usable, "expansion")
    if expansion is not None:
        return Playbook(
            key="trigger_growth",
            name="Trigger: growth",
            motion="outbound",
            framework="Trigger, relevance, value, value-first offer",
            why="They announced growth; more stock means more vehicles to photograph.",
            opener_ids=[expansion.id],
            value_claims=["C1", "C4"],
        )
    vendor = _first(usable, "photo_vendor")
    if vendor is not None:
        return Playbook(
            key="alongside_vendor",
            name=f"Works alongside {vendor.value}",
            motion="outbound",
            framework="Acknowledge current tool, add what it lacks, low-pressure question",
            why=f"They already use {vendor.value}; the email adds to it rather than replacing it.",
            opener_ids=[vendor.id],
            value_claims=["C5", "C2", "C3"],
            cta_claim=None,
            cta="Ask whether a side-by-side comparison would be useful (a yes-or-no question).",
        )
    spin, video = _first(usable, "has_360"), _first(usable, "has_video")
    missing = [e for e in (spin, video) if e is not None and e.value == "no"]
    if missing:
        what = " and ".join("360-degree views" if e.kind == "has_360" else "video" for e in missing)
        return Playbook(
            key="gap_360_video",
            name="Gap: no 360 or video",
            motion="outbound",
            framework="Problem, agitate, solve (PAS), value-first offer",
            why=f"Their vehicle pages have no {what}; shoppers cannot inspect the car online.",
            opener_ids=[e.id for e in missing],
            value_claims=["C2", "C3"],
        )
    photos, width = _first(usable, "photos_per_vehicle"), _first(usable, "image_width")
    count = _number(photos.value) if photos else None
    size = _number(width.value) if width else None
    if (count is not None and count < LOW_PHOTO_COUNT) or (size is not None and size < SOFT_WIDTH):
        ids = [e.id for e in (photos, width) if e is not None]
        return Playbook(
            key="gap_photos",
            name="Gap: few or small photos",
            motion="outbound",
            framework="Problem, agitate, solve (PAS), value-first offer",
            why="Few or small photos per car make listings look thin next to competitors.",
            opener_ids=ids,
            value_claims=["C1", "C4"],
        )
    anchor = photos or _first(usable, "inventory_count") or _first(usable, "platform")
    return Playbook(
        key="observation",
        name="Observation and question",
        motion="outbound",
        framework="Specific observation, one idea, value-first offer",
        why="No strong trigger; the email leads with one specific, verifiable observation.",
        opener_ids=[anchor.id] if anchor else [],
        value_claims=["C1"],
    )


def sequence_step(step: int) -> dict[str, str]:
    """What each touch of the sequence is for (shown to people; follow-ups use it too)."""
    if step <= 1:
        return {"motion": "outbound", "name": "First email", "goal": "Earn a reply"}
    if step == 2:
        return {
            "motion": "inbound",
            "name": "Nurture: new insight and a checklist",
            "goal": "Give something useful before asking again",
        }
    return {
        "motion": "inbound",
        "name": "Polite close and self-serve booking",
        "goal": "Let them choose a time, or end the sequence",
    }
