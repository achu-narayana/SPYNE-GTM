"""Buying signals found by matching the configured phrases against collected text.

This is keyword matching. It finds candidates for later scoring and does not judge
whether a mention really is about buying.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from spyne_gtm.core.config import IcpConfig
from spyne_gtm.core.models import Provenance, RawDocument, Signal, SignalType, SourceType

_SNIPPET_RADIUS = 160
_MARKDOWN_LINK = re.compile(r"!?\[([^\]]*)\]\([^)\s]*(?:\s+\"[^\"]*\")?\)")
_TITLE_STRENGTH = 0.8
_BODY_STRENGTH = 0.5
#: Outside job listings, a job title counts as hiring only near words like these.
_HIRING_CONTEXT = re.compile(
    r"\bhiring\b|\bjob openings?\b|\bapply\b|\bcareers?\b|\bvacanc(?:y|ies)\b|\bwe need\b",
    re.IGNORECASE,
)
#: Public LinkedIn job titles read "Company hiring Role in Place | LinkedIn".
_LINKEDIN_TITLE = re.compile(r"^(?P<company>.{2,80}?) hiring .+? in .+", re.IGNORECASE)


@dataclass(frozen=True)
class Match:
    type: SignalType
    term: str
    snippet: str
    in_title: bool


def signal_terms(
    icp: IcpConfig, *, extra_hiring: Sequence[str] = ()
) -> dict[SignalType, list[str]]:
    return {
        SignalType.HIRING: [*icp.signals.hiring_titles, *extra_hiring],
        SignalType.EXPANSION: list(icp.signals.expansion_phrases),
        SignalType.FUNDING: list(icp.signals.funding_phrases),
        SignalType.PAIN_POINT: list(icp.signals.pain_phrases),
        SignalType.COMPETITOR_MENTION: [*icp.competitors, *icp.photo_vendors],
    }


def _pattern(term: str) -> re.Pattern[str] | None:
    """The phrase as whole words, allowing hyphens between words and a plural."""
    words = [re.escape(w) for w in re.split(r"[\s-]+", term.strip()) if w]
    if not words:
        return None
    body = r"[\s-]+".join(words)
    return re.compile(rf"(?<!\w){body}s?(?!\w)", re.IGNORECASE)


def _snippet(text: str, start: int, end: int) -> str:
    piece = text[max(0, start - _SNIPPET_RADIUS) : end + _SNIPPET_RADIUS]
    return " ".join(piece.split())


def find_matches(
    title: str,
    text: str,
    terms: Mapping[SignalType, Sequence[str]],
    *,
    job_listing: bool = False,
) -> list[Match]:
    """At most one match per signal type. A match in the title wins over one in the body."""
    found: list[Match] = []
    text = _MARKDOWN_LINK.sub(r"\g<1>", text)  # link addresses are not what the page says
    hiring_context = job_listing or bool(_HIRING_CONTEXT.search(f"{title}\n{text}"))
    for kind, phrases in terms.items():
        if kind is SignalType.HIRING and not hiring_context:
            continue
        patterns = [(phrase, p) for phrase in phrases if (p := _pattern(phrase))]
        match = next(
            (Match(kind, ph, title.strip(), True) for ph, p in patterns if p.search(title)),
            None,
        ) or next(
            (
                Match(kind, ph, _snippet(text, hit.start(), hit.end()), False)
                for ph, p in patterns
                if (hit := p.search(text))
            ),
            None,
        )
        if match:
            found.append(match)
    return found


def signals_from_document(
    document: RawDocument,
    terms: Mapping[SignalType, Sequence[str]],
    *,
    job_listing: bool = False,
    company_domain: str | None = None,
) -> list[Signal]:
    title = document.title or ""
    company = None
    if document.source is SourceType.LINKEDIN and (hit := _LINKEDIN_TITLE.match(title)):
        company = hit["company"].strip()
    return [
        Signal(
            company_domain=company_domain,
            company_name=company,
            type=match.type,
            text=match.snippet or title or match.term,
            url=document.url,
            source=document.source,
            published_at=document.published_at,
            strength=_TITLE_STRENGTH if match.in_title else _BODY_STRENGTH,
            confidence=round(document.confidence * 0.9, 2),
            provenance=Provenance(
                source_url=document.url,
                collector=document.collector_used,
                fetched_at=document.fetched_at,
            ),
        )
        for match in find_matches(title, document.content_markdown, terms, job_listing=job_listing)
    ]
