"""ICP scoring by rules. Deterministic, explainable, and immune to text in the inputs.

Only structured fields are read. Free text such as a company name or a signal saying
"tier A" cannot change the result.
"""

from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from spyne_gtm.core.config import AppConfig, NonNegativeInt, Strict, read_yaml
from spyne_gtm.core.models import CompanyType
from spyne_gtm.sales.evidence import Evidence

Tier = Literal["A", "B", "C", "D"]


class Band(Strict):
    below: float | None = None
    at_least: float | None = None
    points: int


class LowResolution(Strict):
    below_width: NonNegativeInt
    points: int


class ScoringRules(Strict):
    photos_per_vehicle: list[Band]
    no_360: int
    no_video: int
    low_resolution: LowResolution
    inventory: list[Band]
    hiring_signal: int
    expansion_signal: int
    dealer_group: int
    uses_photo_vendor: int
    min_coverage_for_tier_a: Annotated[float, Field(ge=0, le=1)]
    tiers: dict[Literal["A", "B", "C"], int]
    target_countries: list[str]
    disqualify_types: list[CompanyType]
    existing_customer_vendors: list[str] = Field(default_factory=list)
    #: Domains of known customers (config/customers.txt), excluded from cold outreach.
    existing_customer_domains: list[str] = Field(default_factory=list)


def load_scoring_rules(config: AppConfig) -> ScoringRules:
    rules = read_yaml(Path(config.root) / "config" / "scoring.yaml", ScoringRules)
    customers = Path(config.root) / "config" / "customers.txt"
    if customers.exists():
        rules.existing_customer_domains += [
            line.split("#")[0].strip().lower()
            for line in customers.read_text(encoding="utf-8").splitlines()
            if line.split("#")[0].strip()
        ]
    return rules


class Reason(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    rule: str
    points: int
    evidence_ids: list[str]


class IcpScore(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    domain: str
    score: Annotated[int, Field(ge=0, le=100)]
    tier: Tier
    coverage: Annotated[float, Field(ge=0, le=1)]
    disqualified: str | None = None
    reasons: list[Reason]
    flags: list[str] = Field(default_factory=list)


_COVERAGE_KINDS = ("photos_per_vehicle", "has_360", "has_video", "image_width", "inventory_count")


def score_company(
    domain: str, evidence: list[Evidence], rules: ScoringRules, *, flags: list[str] | None = None
) -> IcpScore:
    by_kind: dict[str, list[Evidence]] = {}
    for item in evidence:
        by_kind.setdefault(item.kind, []).append(item)
    coverage = sum(kind in by_kind for kind in _COVERAGE_KINDS) / len(_COVERAGE_KINDS)
    all_flags = list(flags or []) + [f for item in evidence for f in item.flags]

    disqualified = None
    for item in by_kind.get("company_type", []):
        if item.value in {t.value for t in rules.disqualify_types}:
            disqualified = f"company type {item.value} is outside the ICP"
    targets = {c.casefold() for c in rules.target_countries}
    for item in by_kind.get("location", []):
        if item.value and item.value.casefold() not in targets:
            disqualified = f"located outside target countries ({item.value})"
    if any(domain == d or domain.endswith(f".{d}") for d in rules.existing_customer_domains):
        disqualified = "existing customer (publicly named by Spyne)"
    customers = {v.casefold() for v in rules.existing_customer_vendors}
    for item in by_kind.get("photo_vendor", []):
        if item.value.casefold() in customers:
            disqualified = f"already uses {item.value} (existing customer)"
    if disqualified:
        return IcpScore(
            domain=domain,
            score=0,
            tier="D",
            coverage=coverage,
            disqualified=disqualified,
            reasons=[],
            flags=all_flags,
        )

    reasons: list[Reason] = []

    def add(rule: str, points: int, items: list[Evidence]) -> None:
        if points:
            reasons.append(Reason(rule=rule, points=points, evidence_ids=[i.id for i in items]))

    if photos := by_kind.get("photos_per_vehicle"):
        value = float(photos[0].value)
        for band in rules.photos_per_vehicle:
            if band.below is not None and value < band.below:
                add(f"fewer than {band.below:g} photos per vehicle", band.points, photos[:1])
                break
    for kind, rule, points in (
        ("has_360", "no 360 view", rules.no_360),
        ("has_video", "no vehicle video", rules.no_video),
    ):
        if (items := by_kind.get(kind)) and items[0].value == "no":
            add(rule, points, items[:1])
    if (width := by_kind.get("image_width")) and int(
        width[0].value
    ) < rules.low_resolution.below_width:
        add(
            f"photos narrower than {rules.low_resolution.below_width}px",
            rules.low_resolution.points,
            width[:1],
        )
    if inventory := by_kind.get("inventory_count"):
        count = int(inventory[0].value)
        for band in rules.inventory:
            if band.at_least is not None and count >= band.at_least:
                add(f"at least {band.at_least:g} vehicles in stock", band.points, inventory[:1])
                break
    if hiring := by_kind.get("hiring"):
        add("hiring for photo or inventory roles", rules.hiring_signal, hiring)
    if expansion := by_kind.get("expansion"):
        add("expanding", rules.expansion_signal, expansion)
    if (kinds := by_kind.get("company_type")) and kinds[0].value == CompanyType.DEALER_GROUP:
        add("dealer group", rules.dealer_group, kinds[:1])
    if vendors := by_kind.get("photo_vendor"):
        add("already uses an imagery vendor", rules.uses_photo_vendor, vendors)

    score = max(0, min(100, sum(r.points for r in reasons)))
    tier: Tier = "D"
    for name in ("A", "B", "C"):
        if score >= rules.tiers[name]:
            tier = name
            break
    if tier == "A" and coverage < rules.min_coverage_for_tier_a:
        tier = "B"
    return IcpScore(
        domain=domain,
        score=score,
        tier=tier,
        coverage=round(coverage, 2),
        reasons=reasons,
        flags=all_flags,
    )
