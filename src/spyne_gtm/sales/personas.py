"""Which team an email should speak to, from public staff titles. No names are used.

The email still goes to the company's general mailbox; the persona only changes the opening
line and the angle of the pitch.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from spyne_gtm.core.models import Contact

#: Checked in order: the team closest to vehicle photos first.
_ROLES: tuple[tuple[str, re.Pattern[str], str], ...] = (
    (
        "inventory",
        re.compile(
            r"inventory|used car manager|pre-?owned|photograph|merchandis|lot manager", re.I
        ),
        "the team that manages your online inventory",
    ),
    (
        "marketing",
        re.compile(r"marketing|digital|internet|e-?commerce|\bbdc\b|social media", re.I),
        "your marketing team",
    ),
    (
        "executive",
        re.compile(
            r"general manager|\bgm\b|owner|dealer principal|president|\bceo\b|partner", re.I
        ),
        "your leadership team",
    ),
)


@dataclass(frozen=True)
class Persona:
    role: str
    #: How the email refers to the reader, e.g. "your marketing team".
    audience: str
    #: The public title that set the role (kept for the reviewer, never put in the email).
    title: str


def pick_persona(contacts: Sequence[Contact]) -> Persona | None:
    titles = [c.title for c in contacts if c.title]
    for role, pattern, audience in _ROLES:
        for title in titles:
            if pattern.search(title):
                return Persona(role, audience, title)
    return None
