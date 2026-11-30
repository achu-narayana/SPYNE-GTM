"""End-to-end GTM demo on invented dealers. Nothing is sent: emails become .eml files.

    python scripts/demo_gtm.py                 # offline stand-in model, local CRM
    python scripts/demo_gtm.py --model auto    # free providers from .env (falls back to template)
    python scripts/demo_gtm.py --live-crm      # also mirror into the Comp AI CRM from .env

Everything happens in a fresh folder (printed at the start), so the project database is
untouched. The person's approvals are simulated: the first drafts are approved and one is
rejected, as a reviewer would.
"""

import argparse
import asyncio
import json
import os
import shutil
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def show(title: str, value: Any = None) -> None:
    print(f"\n=== {title}")
    if value is not None:
        print(json.dumps(value, indent=2, ensure_ascii=False, default=str))


def prepare(workdir: Path) -> Path:
    """A private copy of the config, the .env and an empty data folder."""
    config_dir = workdir / "config"
    shutil.copytree(ROOT / "config", config_dir)
    if (ROOT / ".env").exists():
        shutil.copy(ROOT / ".env", workdir / ".env")
    os.environ["GTM_DATABASE_URL"] = f"sqlite+aiosqlite:///{(workdir / 'gtm.db').as_posix()}"
    os.environ["GTM_OUTBOX_DIR"] = str(workdir / "outbox")
    os.environ["GTM_KILL_FILE"] = str(workdir / "KILL")
    os.environ.setdefault("GTM_LOG_LEVEL", "WARNING")
    return config_dir


async def main(model: str, live_crm: bool, workdir: Path) -> int:
    config_dir = prepare(workdir)
    from spyne_gtm.agents.campaign import book_meeting, decide, ingest_inbox, report, run_campaign
    from spyne_gtm.agents.daily import run_daily
    from spyne_gtm.agents.followups import run_followups
    from spyne_gtm.agents.runtime import agent_runtime
    from spyne_gtm.core.config import load_config
    from spyne_gtm.core.log import configure_logging
    from spyne_gtm.crm.base import GtmStage
    from spyne_gtm.evals.runner import run_evals
    from spyne_gtm.outreach.experiments import SubjectExperiment
    from spyne_gtm.outreach.safety import KILL_SETTING
    from spyne_gtm.sales.groups import GroupStore
    from spyne_gtm.sales.synthetic_replies import write_replies

    config = load_config(config_dir)
    configure_logging("WARNING", json_output=True)
    print(f"Demo folder: {workdir}")

    async with agent_runtime(config, model_mode=model, local_crm=not live_crm) as rt:
        show(
            "1. Model and services",
            {
                "model": rt.model_mode,
                "crm": rt.gtm.crm.name,
                "memory": rt.memory.name,
                "tracing": rt.tracer.enabled,
            },
        )

        loaded = await rt.gtm.leads.load(ROOT / "data_synthetic" / "leads.jsonl")
        scores = await rt.gtm.leads.score_all(rt.gtm.rules)
        tiers: dict[str, int] = {}
        for s in scores:
            tiers[s.tier] = tiers.get(s.tier, 0) + 1
        show(
            "2. Leads loaded and scored by rules",
            {
                "loaded": loaded,
                "tiers": dict(sorted(tiers.items())),
                "disqualified": [s.domain for s in scores if s.disqualified],
                "flagged_for_injection_text": [s.domain for s in scores if s.flags],
            },
        )

        evals = await run_evals(rt, ROOT / "evals" / "data")
        show(
            "3. Evals",
            {k: evals[k]["score"] for k in ("icp", "grounding", "replies", "injection_held")}
            | {"passed": evals["passed"]},
        )

        companies = [
            c
            for x in await rt.gtm.leads.domains()
            if (c := await rt.gtm.storage.get_company(x)) is not None
        ]
        groups = await GroupStore(rt.gtm.database).rebuild(companies)
        show("3b. Dealer groups (shared phone)", {"groups": groups})

        runs = await run_campaign(rt, tiers=("A", "B"), limit=8)
        show("4. Campaign: drafts written, fact-checked, critiqued", [r.__dict__ for r in runs])

        drafts = await rt.outreach.drafts(status="awaiting_approval")
        if drafts:
            first = drafts[0]
            show(
                f"5. Draft {first.id} for {first.domain} (what the reviewer sees)",
                {
                    "subject": first.content.subject,
                    "body": first.content.body,
                    "writer": first.writer,
                    "critic": json.loads(first.critic_json or "null"),
                },
            )
        decisions = []
        for index, row in enumerate(drafts):
            decision = {"decision": "approved", "by": "demo reviewer"}
            if index == len(drafts) - 1 and len(drafts) > 2:
                decision = {"decision": "rejected", "by": "demo reviewer", "reason": "tone"}
            decisions.append((await decide(rt, row.id, decision)).__dict__)  # type: ignore[arg-type]
        show("6. Reviewer decisions, then the safety gate", decisions)

        outbox = await rt.outreach.outbox()
        if outbox:
            email_text = await asyncio.to_thread(Path(outbox[0].path).read_text, "utf-8")
            show("7. One email as written to the outbox", email_text)

        inbox = workdir / "inbox"
        write_replies(outbox, inbox)
        show("8. Replies processed (rules first, then the model)", await ingest_inbox(rt, inbox))

        for row in await rt.outreach.drafts(status="awaiting_approval"):
            await decide(rt, row.id, {"decision": "approved", "by": "demo reviewer"})
        show("9. Reply drafts approved and sent (interested replies include the booking link)")

        later = datetime.now(UTC) + timedelta(days=4)
        due = await run_followups(rt, now=later)
        show("9b. Four days later: follow-ups for leads with no reply", due)
        interested = next(
            (r for r in await rt.gtm.leads.all_leads() if r.stage == GtmStage.INTERESTED.value),
            None,
        )
        if interested is not None:
            show(
                "9c. Demo booked with the interested dealer",
                await book_meeting(
                    rt, interested.domain, datetime.now(UTC) + timedelta(days=2), "from demo"
                ),
            )
        test = rt.settings.experiments.subject_lines
        if test is not None:
            test_status = await SubjectExperiment(test, rt.outreach).status()
            show(
                "9d. Subject-line test",
                {
                    "ready": test_status.ready,
                    "reason": test_status.reason,
                    "variants": [v.__dict__ for v in test_status.variants],
                },
            )

        status = await rt.autonomy.unlock()
        show(
            "10. Try to unlock auto-send",
            {
                "unlocked": status.level == 1,
                "missing": status.reasons,
                "stats": status.stats,
            },
        )

        await rt.outreach.set_setting(KILL_SETTING, "on")
        stopped = await run_campaign(rt, tiers=("A", "B", "C"), limit=2)
        await rt.outreach.set_setting(KILL_SETTING, "off")
        show("11. Kill switch on: campaign stops", [r.__dict__ for r in stopped])

        show("12. Report", await report(rt))
        daily = await run_daily(rt, discover=False, audit=False, watch=False, campaign=False)
        show("13. Daily digest written", daily["digest"])
    print(f"\nEmails written: {workdir / 'outbox'}")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--model", choices=["fake", "auto", "none"], default="fake")
    parser.add_argument("--live-crm", action="store_true")
    parser.add_argument("--keep", type=Path, help="Use this folder instead of a temporary one.")
    args = parser.parse_args()
    folder = args.keep or Path(tempfile.mkdtemp(prefix="spyne-gtm-demo-"))
    if args.keep:
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir(parents=True)
    sys.exit(asyncio.run(main(args.model, args.live_crm, folder)))
