"""schema.org JSON-LD, the most reliable structured source when a site provides it."""

import json
import re
from collections.abc import Iterator
from typing import Any

from bs4 import BeautifulSoup

ORGANIZATION_TYPES = frozenset(
    {"organization", "localbusiness", "autodealer", "automotivebusiness", "corporation", "store"}
)
VEHICLE_TYPES = frozenset({"vehicle", "car", "motorcycle", "motorizedbicycle", "busortrain"})
_MAX_DEPTH = 12


def _walk(value: Any, depth: int = 0) -> Iterator[dict[str, Any]]:
    if depth > _MAX_DEPTH:
        return
    if isinstance(value, dict):
        if "@type" in value:
            yield value
        for child in value.values():
            yield from _walk(child, depth + 1)
    elif isinstance(value, list):
        for child in value:
            yield from _walk(child, depth + 1)


def json_ld(html: str) -> list[dict[str, Any]]:
    """Every typed object in the page's JSON-LD blocks. Broken blocks are ignored."""
    nodes: list[dict[str, Any]] = []
    for script in BeautifulSoup(html, "lxml").find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.get_text(), strict=False)
        except (json.JSONDecodeError, RecursionError):
            continue
        nodes.extend(_walk(data))
    return nodes


def types_of(node: dict[str, Any]) -> set[str]:
    raw = node.get("@type")
    values = raw if isinstance(raw, list) else [raw]
    return {re.split(r"[/#:]", v)[-1].casefold() for v in values if isinstance(v, str)}


def of_type(nodes: list[dict[str, Any]], *names: str | frozenset[str]) -> list[dict[str, Any]]:
    wanted: set[str] = set()
    for name in names:
        wanted |= {name.casefold()} if isinstance(name, str) else set(name)
    return [node for node in nodes if types_of(node) & wanted]


def text_of(value: Any) -> str | None:
    """A trimmed string from a JSON-LD value, which may be a string, number, list or object."""
    if isinstance(value, list):
        value = value[0] if value else None
    if isinstance(value, dict):
        value = value.get("name") or value.get("@value")
    if isinstance(value, bool) or not isinstance(value, str | int | float):
        return None
    return " ".join(str(value).split()) or None
