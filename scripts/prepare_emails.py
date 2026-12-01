"""Writes a personalised first email for every dealer, for the hosted demo to show.

    python scripts/prepare_emails.py [--fresh] [--only domain ...]

Works on a scratch database built from data_public/dealers.jsonl and the invented dealers,
so the working database is not touched. Each email goes through the normal pipeline:
strategy from the dealer's evidence, the AI writer (free models; the strategy template if
none can answer), the fact check and the critic. Results are saved after every dealer to
data_public/emails.jsonl, so a run can be stopped and resumed. Nothing is sent.
"""

import argparse
import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data_public" / "emails.jsonl"


def load_existing() -> dict[str, dict[str, object]]:
    if not OUT.is_file():
        return {}
    rows = (json.loads(line) for line in OUT.read_text(encoding="utf-8").splitlines() if line)
    return {str(r["domain"]): r for r in rows}


def save(rows: dict[str, dict[str, object]]) -> None:
    lines = [json.dumps(rows[d], ensure_ascii=False, sort_keys=True) for d in sorted(rows)]
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")


async def prepare(fresh: bool, only: list[str]) -> dict[str, int]:
    from spyne_gtm.agents.campaign import run_campaign
    from spyne_gtm.agents.runtime import agent_runtime
    from spyne_gtm.agents.strategy import choose_playbook
    from spyne_gtm.core.config import load_config

    rows = {} if fresh else load_existing()
    counts = {"written": 0, "kept": len(rows), "skipped": 0}
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["GTM_DATABASE_URL"] = f"sqlite+aiosqlite:///{Path(tmp, 'g.db').as_posix()}"
        os.environ["GTM_OUTBOX_DIR"] = str(Path(tmp, "outbox"))
        config = load_config(ROOT / "config")
        async with agent_runtime(config, model_mode="auto", local_crm=True) as rt:
            await rt.gtm.leads.load(ROOT / "data_public" / "dealers.jsonl")
            await rt.gtm.leads.load(ROOT / "data_synthetic" / "leads.jsonl")
            await rt.gtm.leads.score_all(rt.gtm.rules)
            if rt.router is not None:
                rt.router.max_calls = None  # one-off job; the free-tier quotas still apply
            leads = [lead for lead in await rt.gtm.leads.all_leads() if lead.stage == "scored"]
            for lead in leads:
                if only and lead.domain not in only:
                    continue
                if lead.domain in rows and not only:
                    continue
                started = time.time()
                runs = await run_campaign(rt, domains=(lead.domain,), limit=1, preview=True)
                run = runs[0] if runs else None
                draft = await rt.outreach.draft(run.draft_id) if run and run.draft_id else None
                if draft is None:
                    counts["skipped"] += 1
                    print(f"skip {lead.domain}: {run.detail if run else 'no result'}", flush=True)
                    continue
                facts = await rt.gtm.leads.evidence(lead.domain)
                by_id = {e.id: e for e in facts}
                playbook = choose_playbook(facts)
                critic = json.loads(draft.critic_json) if draft.critic_json else None
                rows[lead.domain] = {
                    "domain": lead.domain,
                    "subject": draft.content.subject,
                    "body": draft.content.body,
                    "sentences": [
                        {
                            "text": s.text,
                            "sources": [
                                {"id": i, "fact": by_id[i].fact, "url": by_id[i].source_url}
                                for i in s.evidence_ids
                                if i in by_id
                            ]
                            + (
                                [{"id": s.claim_id, "fact": rt.settings.claims.get(s.claim_id, "")}]
                                if s.claim_id
                                else []
                            ),
                        }
                        for s in draft.content.sentences
                    ],
                    "writer": draft.writer,
                    "status": draft.status,
                    "fact_check": json.loads(draft.grounding_json),
                    "critic": critic.get("verdict") if critic else None,
                    "tier": lead.tier,
                    "strategy": playbook.name,
                    "framework": playbook.framework,
                    "why": playbook.why,
                    "written_at": int(time.time()),
                }
                save(rows)
                counts["written"] += 1
                print(
                    f"{lead.domain}: {draft.status} by {draft.writer}"
                    f" ({playbook.name}, {time.time() - started:.0f}s)",
                    flush=True,
                )
    return counts


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT / "src"))
    parser = argparse.ArgumentParser()
    parser.add_argument("--fresh", action="store_true")
    parser.add_argument("--only", nargs="*", default=[])
    args = parser.parse_args()
    print(asyncio.run(prepare(args.fresh, args.only)))
