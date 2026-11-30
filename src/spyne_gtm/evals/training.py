"""Exports labelled replies for fine-tuning the reply classifier (Unsloth notebook).

Rows come from the eval set (hand-labelled) and from processed replies whose label came
from a model or a person. Reply text is already redacted and cleaned when stored. Rules-only
labels (unsubscribe, bounce, out of office) are left out: the app handles them without a model.
"""

import asyncio
import json
from pathlib import Path

from sqlalchemy import select

from spyne_gtm.agents.runtime import AgentRuntime
from spyne_gtm.outreach.store import ReplyRow

MODEL_LABELS = {"interested", "question", "not_now", "not_interested", "other"}


async def export_training(rt: AgentRuntime, eval_file: Path, out: Path) -> dict[str, int]:
    rows: list[dict[str, str]] = []
    text = await asyncio.to_thread(eval_file.read_text, "utf-8")
    for line in text.splitlines():
        if line.strip():
            case = json.loads(line)
            if case["expected"] in MODEL_LABELS and not case.get("injection"):
                rows.append({"text": case["text"], "label": case["expected"], "source": "eval"})
    async with rt.outreach.db.read() as session:
        replies = list((await session.execute(select(ReplyRow))).scalars())
    for reply in replies:
        if (
            reply.label in MODEL_LABELS
            and reply.decided_by != "rules"
            and reply.text
            and (reply.flags_json == "[]")
        ):
            source = "synthetic_reply" if reply.synthetic else "reply"
            rows.append({"text": reply.text, "label": reply.label, "source": source})
    await asyncio.to_thread(out.parent.mkdir, parents=True, exist_ok=True)
    body = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    await asyncio.to_thread(out.write_text, body, "utf-8")
    counts: dict[str, int] = {}
    for row in rows:
        counts[row["label"]] = counts.get(row["label"], 0) + 1
    return {"rows": len(rows), **counts}
