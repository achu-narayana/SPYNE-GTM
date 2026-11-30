"""Recognise the kind of page from its URL and link text. English-language sites."""

import re
from enum import StrEnum
from urllib.parse import unquote, urlsplit

VIN = re.compile(r"(?<![A-Z0-9])(?=[A-Z0-9]*\d)(?=[A-Z0-9]*[A-Z])[A-HJ-NPR-Z0-9]{17}(?![A-Z0-9])")
_YEAR = r"(?:19[89]\d|20[0-4]\d)"
_VDP_PATH = re.compile(
    rf"/(?:vehicle|vehicles|vdp|inventory|used|new|certified|cars?|detail|auto)s?/"
    rf"(?:[^?#]*?[/_-])?{_YEAR}[/_-][a-z]",
    re.IGNORECASE,
)
# Vehicle pages addressed by an id only: /cars/<uuid>, /vehicle/1234567, /vdp/22590625.
_VDP_ID_PATH = re.compile(
    r"/(?:cars?|vehicles?|vdp|inventory|details?|vehicle-details|listings?)/"
    r"(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|\d{5,})(?:/|$)",
    re.IGNORECASE,
)
_ASSET = re.compile(
    r"\.(?:jpe?g|png|gif|webp|avif|svg|ico|pdf|zip|mp4|webm|mp3|css|js|json|xml|docx?|xlsx?)$",
    re.IGNORECASE,
)


class PageType(StrEnum):
    INVENTORY = "inventory"
    VDP = "vdp"
    ABOUT = "about"
    TEAM = "team"
    CAREERS = "careers"
    CONTACT = "contact"
    OTHER = "other"


# Checked in order; the first match wins.
_RULES: tuple[tuple[PageType, re.Pattern[str]], ...] = (
    (
        PageType.CAREERS,
        re.compile(r"career|employment|join[ -]?our[ -]?team|we.?re[ -]hiring|\bjobs\b"),
    ),
    (PageType.TEAM, re.compile(r"meet[ -]?(?:the|our)|\bstaff\b|our[ -]?team|\bteam\b|leadership")),
    (
        PageType.INVENTORY,
        re.compile(
            r"inventory|(?:used|new|certified|pre[ -]?owned)[ -]?(?:cars|vehicles|trucks|suvs)"
            r"|searchused|searchnew|vehicles[ -]for[ -]sale|showroom"
        ),
    ),
    (PageType.ABOUT, re.compile(r"\babout\b|our[ -]?story|who[ -]we[ -]are|dealership[ -]info")),
    (PageType.CONTACT, re.compile(r"\bcontact\b|directions|hours")),
)


def is_asset_url(url: str) -> bool:
    return bool(_ASSET.search(urlsplit(url).path))


def classify_url(url: str, link_text: str = "") -> PageType:
    path = unquote(urlsplit(url).path)
    if (
        _VDP_PATH.search(path)
        or _VDP_ID_PATH.search(path)
        or VIN.search(path.upper().replace("-", " ").replace("/", " "))
    ):
        return PageType.VDP
    for source in (path.lower().replace("_", "-"), link_text.lower()):
        spaced = source.replace("/", " ")
        for kind, pattern in _RULES:
            if pattern.search(spaced):
                return kind
    return PageType.OTHER
