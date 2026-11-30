"""Typed form of ``config/gtm.yaml``."""

import os
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, field_validator

from spyne_gtm.core.config import AppConfig, NonNegativeInt, PositiveInt, Strict, read_yaml

Rate = Annotated[float, Field(ge=0, le=1)]
Tier = Literal["A", "B", "C"]


class Sender(Strict):
    name: str
    company: str
    address: str
    postal_address: str
    unsubscribe_address: str

    @field_validator("company", "name", "address", "unsubscribe_address")
    @classmethod
    def _not_spyne(cls, value: str) -> str:
        if "spyne" in value.casefold():
            raise ValueError("the demo must not send under Spyne's name")
        return value


class Limits(Strict):
    per_day: PositiveInt = 20
    per_domain_days: PositiveInt = 30
    min_gap_seconds: NonNegativeInt = 0


class AutonomyRules(Strict):
    min_decisions: PositiveInt = 30
    min_unedited_approval_rate: Rate = 0.9
    max_factual_rejections: NonNegativeInt = 0
    max_bounce_rate: Rate = 0.02
    max_unsubscribe_rate: Rate = 0.05
    sample_review_rate: Rate = 0.2
    tiers: list[Literal["A", "B", "C"]] = Field(default_factory=lambda: list[Tier](["A"]))


class Budget(Strict):
    max_llm_calls_per_run: PositiveInt = 120
    leads_per_run: PositiveInt = 30


class SubjectTest(Strict):
    enabled: bool = True
    variants: dict[
        Annotated[str, Field(pattern=r"^S\d{1,2}$")],
        Annotated[str, Field(min_length=3, max_length=120)],
    ]
    min_sends_per_variant: PositiveInt = 30
    min_lift: Rate = 0.05

    @field_validator("variants")
    @classmethod
    def _plain(cls, value: dict[str, str]) -> dict[str, str]:
        for text in value.values():
            if any(ch.isdigit() for ch in text) or "spyne" in text.casefold():
                raise ValueError("subject variants may not contain numbers or Spyne's name")
        return value


class Experiments(Strict):
    subject_lines: SubjectTest | None = None


class Followups(Strict):
    enabled: bool = True
    days: list[PositiveInt] = Field(default_factory=lambda: [3, 7])


class Daily(Strict):
    discover_queries: list[str] = Field(default_factory=list)
    discover_limit: PositiveInt = 10
    audit_new_limit: NonNegativeInt = 5
    watch: bool = True
    campaign_tiers: list[Tier] = Field(default_factory=lambda: list[Tier](["A", "B"]))
    digest_dir: Path = Path("data/digests")


class GtmSettings(Strict):
    sender: Sender
    outbox_dir: Path
    kill_file: Path
    limits: Limits = Field(default_factory=Limits)
    autonomy: AutonomyRules = Field(default_factory=AutonomyRules)
    budget: Budget = Field(default_factory=Budget)
    claims: dict[Annotated[str, Field(pattern=r"^C\d{1,2}$")], str]
    experiments: Experiments = Field(default_factory=Experiments)
    booking_url: str | None = None
    followups: Followups = Field(default_factory=Followups)
    daily: Daily = Field(default_factory=Daily)


def load_gtm_settings(config: AppConfig) -> GtmSettings:
    settings = read_yaml(Path(config.root) / "config" / "gtm.yaml", GtmSettings)
    if outbox := os.environ.get("GTM_OUTBOX_DIR"):
        settings.outbox_dir = Path(outbox)
    if kill := os.environ.get("GTM_KILL_FILE"):
        settings.kill_file = Path(kill)
    if not settings.daily.digest_dir.is_absolute():
        settings.daily.digest_dir = Path(config.root) / settings.daily.digest_dir
    for name in ("outbox_dir", "kill_file"):
        path: Path = getattr(settings, name)
        if not path.is_absolute():
            setattr(settings, name, Path(config.root) / path)
    return settings
