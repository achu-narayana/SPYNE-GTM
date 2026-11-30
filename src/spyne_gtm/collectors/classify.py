"""Decide what a fetched page actually is.

The crawler library's own block heuristic flags small but valid pages, so status,
challenge markers and expected selectors are judged here.
"""

from collections.abc import Sequence

from bs4 import BeautifulSoup

from spyne_gtm.core.models import CollectOutcome

#: Markers that identify a challenge or block page. Some also appear on normal pages,
#: so they count only with an error status or very little visible text.
_CHALLENGE_MARKERS = (
    "cf-chl-",
    "challenge-platform",
    "cf-error-code",
    "just a moment...",
    "attention required! | cloudflare",
    "pardon our interruption",
    "captcha-delivery.com",
    "px-captcha",
    "_incapsula_resource",
    "incapsula incident id",
    "sucuri website firewall",
    "g-recaptcha",
    "h-captcha",
    "verify you are human",
)
_SHORT_PAGE_CHARS = 600
_EMPTY_PAGE_CHARS = 40


def visible_text(soup: BeautifulSoup) -> str:
    parts = (
        str(node)
        for node in soup.find_all(string=True)
        if node.parent is not None
        and node.parent.name not in {"script", "style", "noscript", "template", "title"}
        and type(node).__name__ == "NavigableString"
    )
    return " ".join(" ".join(parts).split())


def classify_page(
    status: int | None,
    html: str,
    *,
    error: str = "",
    expected_selectors: Sequence[str] = (),
) -> tuple[CollectOutcome, str]:
    if status == 429:
        return CollectOutcome.RATE_LIMITED, "HTTP 429"
    if status in (401, 403):
        return CollectOutcome.BLOCKED, f"HTTP {status}"
    soup = BeautifulSoup(html, "lxml")
    text = visible_text(soup)
    lowered = html.lower()
    marker = next((m for m in _CHALLENGE_MARKERS if m in lowered), None)
    failing = status is not None and status >= 400
    if marker and (failing or len(text) < _SHORT_PAGE_CHARS):
        return CollectOutcome.BLOCKED, f"challenge page ({marker})"
    if failing:
        return CollectOutcome.ERROR, f"HTTP {status}"
    if "wait condition failed" in error.lower():
        return CollectOutcome.INCOMPLETE, "wait condition was not met"
    if not html or status is None:
        return CollectOutcome.ERROR, (error.strip().splitlines() or ["no response"])[0][:300]
    missing = [s for s in expected_selectors if soup.select_one(s) is None]
    if missing:
        return CollectOutcome.INCOMPLETE, f"missing selectors: {', '.join(missing)}"
    if len(text) < _EMPTY_PAGE_CHARS and soup.find("img") is None:
        return CollectOutcome.INCOMPLETE, "page has almost no content"
    return CollectOutcome.OK, ""
