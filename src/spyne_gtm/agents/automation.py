"""The email autopilot as a switch on the platform.

When it is on, the server runs the daily routine once a day (whenever it is awake): rescore
leads, write a personalised first email for the top dealers in the chosen tiers, draft due
follow-ups, and report. Each email is written from that dealer's own evidence (photo counts,
inventory, hiring posts...) and checked by the fact check and the critic. It then waits for
your approval, or is sent by the safety gate once auto-send has been earned. In this demo the
gate only sends to invented .test dealers; emails for real dealers stay as previews.
"""

import json
import os
import time
from typing import Any, Literal

from pydantic import BaseModel, Field

from spyne_gtm.agents.runtime import AgentRuntime

SETTING = "automation"
LAST_RUN = "automation_last_run"
EVERY_SECONDS = 24 * 3600
TierName = Literal["A", "B", "C"]


class AutomationSettings(BaseModel):
    enabled: bool = False
    tiers: list[TierName] = Field(default_factory=lambda: list[TierName](["A", "B"]), min_length=1)
    daily_limit: int = Field(default=5, ge=1, le=30)
    followups: bool = True


async def load_settings(rt: AgentRuntime) -> AutomationSettings:
    raw = await rt.outreach.get_setting(SETTING)
    return AutomationSettings.model_validate_json(raw) if raw else AutomationSettings()


async def save_settings(rt: AgentRuntime, settings: AutomationSettings) -> None:
    await rt.outreach.set_setting(SETTING, settings.model_dump_json())


async def last_run(rt: AgentRuntime) -> dict[str, Any] | None:
    raw = await rt.outreach.get_setting(LAST_RUN)
    return json.loads(raw) if raw else None


def is_due(settings: AutomationSettings, last: dict[str, Any] | None, now: float) -> bool:
    return settings.enabled and (last is None or now - float(last["at"]) >= EVERY_SECONDS)


def live_research_allowed(rt: AgentRuntime) -> bool:
    """Visiting real websites needs a contact in the User-Agent and a host that allows it."""
    off = os.environ.get("GTM_LIVE_AUDIT", "on").lower() == "off"
    return rt.gtm.config.has_contact_in_user_agent and not off


async def run_now(
    rt: AgentRuntime, settings: AutomationSettings, *, trigger: str
) -> dict[str, Any]:
    from spyne_gtm.agents.daily import run_daily

    live = live_research_allowed(rt)
    started = time.time()
    steps = await run_daily(
        rt,
        discover=live,
        audit=live,
        watch=live,
        campaign=True,
        tiers=tuple(settings.tiers),
        limit=settings.daily_limit,
        followups=settings.followups,
    )
    waiting = await rt.outreach.drafts(status="awaiting_approval")
    result = {
        "at": started,
        "trigger": trigger,
        "seconds": round(time.time() - started),
        "first_emails": steps.get("campaign", {}),
        "followups": len(steps.get("followups", [])),
        "waiting_for_approval": len(waiting),
        "research": "on" if live else "off on this server",
    }
    await rt.outreach.set_setting(LAST_RUN, json.dumps(result))
    return result
