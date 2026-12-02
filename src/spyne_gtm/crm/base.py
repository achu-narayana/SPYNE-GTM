"""What every CRM connector offers, and the checks applied before anything is sent to one."""

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Protocol

from pydantic import BaseModel, ConfigDict, Field, field_validator

from spyne_gtm.core.compliance import ComplianceGuard
from spyne_gtm.core.urls import normalize_domain
from spyne_gtm.sales.demo import is_reserved_domain

ShortText = Annotated[str, Field(min_length=1, max_length=200)]
NoteText = Annotated[str, Field(max_length=4000)]


class CrmRefused(Exception):
    """The record may not be sent to the CRM."""


class GtmStage(StrEnum):
    """Where a lead is in our pipeline. Kept in the CRM as a text field."""

    NEW = "new"
    SCORED = "scored"
    DISQUALIFIED = "disqualified"
    DRAFTED = "drafted"
    AWAITING_APPROVAL = "awaiting_approval"
    SENT = "sent"
    REPLIED = "replied"
    INTERESTED = "interested"
    MEETING = "meeting"
    NOT_INTERESTED = "not_interested"
    UNSUBSCRIBED = "unsubscribed"
    BOUNCED = "bounced"


class DealStage(StrEnum):
    """Deal stages, from first contact to a closed deal."""

    DEMO_BOOKED = "DEMO_BOOKED"
    QUALIFIED_TO_BUY = "QUALIFIED_TO_BUY"
    UNQUALIFIED_TO_BUY = "UNQUALIFIED_TO_BUY"
    DECISION_MAKER_BOUGHT_IN = "DECISION_MAKER_BOUGHT_IN"
    CONTRACT_SENT = "CONTRACT_SENT"
    CLOSED_WON = "CLOSED_WON"
    CLOSED_LOST = "CLOSED_LOST"


#: Only replies open a deal; earlier stages are tracked on the company.
DEAL_STAGE_FOR: dict[GtmStage, DealStage] = {
    GtmStage.INTERESTED: DealStage.QUALIFIED_TO_BUY,
    GtmStage.MEETING: DealStage.DEMO_BOOKED,
    GtmStage.NOT_INTERESTED: DealStage.CLOSED_LOST,
    GtmStage.UNSUBSCRIBED: DealStage.CLOSED_LOST,
}


class CrmCompany(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    domain: str
    name: ShortText
    stage: GtmStage
    icp_score: Annotated[int, Field(ge=0, le=100)] | None = None
    icp_tier: Annotated[str, Field(pattern="^[ABCD]$")] | None = None
    #: Where the record came from, e.g. "synthetic". Shown in the CRM so nobody mistakes
    #: demo data for real accounts.
    data_source: ShortText = "synthetic"

    @field_validator("domain")
    @classmethod
    def _domain(cls, value: str) -> str:
        return normalize_domain(value)


class CrmHealth(BaseModel):
    ok: bool
    name: str
    detail: str


class CrmAdapter(Protocol):
    name: str

    async def check(self) -> CrmHealth: ...

    async def upsert_company(self, company: CrmCompany) -> str: ...

    async def upsert_deal(self, domain: str, title: str, stage: DealStage) -> str: ...

    async def add_note(self, domain: str, subject: str, body: str) -> str: ...

    async def create_task(self, domain: str, subject: str, due_at: datetime) -> str: ...


class CrmPolicy:
    """Applied by every connector before a write.

    In demo mode only reserved test domains are accepted, and personal emails or phone numbers
    are removed from note text.
    """

    def __init__(self, guard: ComplianceGuard, *, demo_mode: bool = True) -> None:
        self._guard = guard
        self.demo_mode = demo_mode

    def domain(self, value: str) -> str:
        try:
            domain = normalize_domain(value)
        except ValueError as exc:
            raise CrmRefused(f"not a domain: {value!r}") from exc
        if self.demo_mode and not is_reserved_domain(domain):
            raise CrmRefused(f"demo mode accepts only reserved test domains, not {domain}")
        return domain

    def text(self, value: str, limit: int) -> str:
        cleaned = self._guard.redact_personal_data(value).strip()
        return cleaned[:limit]
