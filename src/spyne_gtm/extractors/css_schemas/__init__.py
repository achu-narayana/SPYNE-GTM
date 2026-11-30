"""Registry of CSS extraction schemas applied with ``JsonCssExtractionStrategy``.

Add a platform by dropping a ``<name>.json`` file in this folder; see the README.
"""

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from crawl4ai import JsonCssExtractionStrategy
from pydantic import BaseModel, ConfigDict, Field

from spyne_gtm.core.models import FetchedPage
from spyne_gtm.extractors.pages import PageType, classify_url

SCHEMA_DIR = Path(__file__).parent


class CssSchema(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    name: str
    page_types: list[PageType] = Field(min_length=1)
    #: Any of these in the page source selects the schema.
    detect: list[str] = Field(min_length=1)
    #: URL of the real page the selectors were checked on, or null if never checked.
    verified_on: str | None = None
    extraction: dict[str, Any] = Field(alias="schema")

    def matches(self, page: FetchedPage) -> bool:
        html = page.html.lower()
        return classify_url(page.final_url) in self.page_types and any(
            marker.lower() in html for marker in self.detect
        )

    def extract(self, page: FetchedPage) -> list[dict[str, Any]]:
        strategy = JsonCssExtractionStrategy(self.extraction)
        items: list[dict[str, Any]] = strategy.extract(page.final_url, page.html)
        return [item for item in items if item]


@lru_cache
def load_schemas(directory: Path = SCHEMA_DIR) -> tuple[CssSchema, ...]:
    return tuple(
        CssSchema.model_validate(json.loads(path.read_text(encoding="utf-8")))
        for path in sorted(directory.glob("*.json"))
    )


def extract_with_css(
    page: FetchedPage, schemas: tuple[CssSchema, ...] | None = None
) -> tuple[str, list[dict[str, Any]]] | None:
    """Result of the first matching schema that finds something."""
    for schema in schemas if schemas is not None else load_schemas():
        if schema.matches(page) and (items := schema.extract(page)):
            return schema.name, items
    return None
