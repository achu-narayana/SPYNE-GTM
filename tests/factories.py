from typing import Any

from spyne_gtm.core.models import (
    Company,
    Contact,
    Provenance,
    RawDocument,
    Signal,
    SignalType,
    SourceType,
    content_hash,
)


def provenance(url: str = "https://example-motors.com/", collector: str = "test") -> Provenance:
    return Provenance(source_url=url, collector=collector)


def company(**overrides: Any) -> Company:
    data: dict[str, Any] = {
        "name": "Example Motors",
        "domain": "example-motors.com",
        "sources": [provenance()],
        "confidence": 0.5,
    }
    return Company(**(data | overrides))


def contact(**overrides: Any) -> Contact:
    data: dict[str, Any] = {
        "name": "Jane Doe",
        "title": "Inventory Manager",
        "company_domain": "example-motors.com",
        "source": SourceType.WEB,
        "provenance": provenance(),
        "confidence": 0.7,
    }
    return Contact(**(data | overrides))


def signal(**overrides: Any) -> Signal:
    data: dict[str, Any] = {
        "type": SignalType.PAIN_POINT,
        "text": "Our photo turnaround takes a week",
        "url": "https://www.reddit.com/r/askcarsales/comments/abc/",
        "source": SourceType.REDDIT,
        "strength": 0.4,
        "confidence": 0.6,
        "provenance": provenance(),
    }
    return Signal(**(data | overrides))


def document(**overrides: Any) -> RawDocument:
    body = overrides.pop("body", "<h1>Hello</h1>")
    data: dict[str, Any] = {
        "url": "https://example-motors.com/",
        "source": SourceType.WEB,
        "content_markdown": "# Hello",
        "html_hash": content_hash(body),
        "status_code": 200,
        "collector_used": "test",
    }
    return RawDocument(**(data | overrides))
