"""Builds the lead knowledge graph and writes it as one interactive HTML page.

Nodes: companies (coloured by ICP tier, sized by score), states, website platforms, imagery
vendors, signal types and website posts. Edges link each company to what is known about it.
New posts from unread alerts are highlighted. All text is escaped in the page.
"""

import json
from collections import Counter
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path
from typing import Any

from spyne_gtm.monitor.store import WatchStore
from spyne_gtm.sales.groups import GroupStore
from spyne_gtm.sales.services import GtmServices

TEMPLATE = "graph_template.html"


async def build_graph(gtm: GtmServices) -> dict[str, Any]:
    watch = WatchStore(gtm.database)
    groups = await GroupStore(gtm.database).all()
    nodes: dict[str, dict[str, Any]] = {}
    edges: list[dict[str, Any]] = []
    unread = await watch.alerts(unread=True, limit=500)
    new_post_ids = {a.post_id for a in unread if a.post_id}
    alerts_by_domain: dict[str, list[dict[str, Any]]] = {}
    for alert in await watch.alerts(limit=200):
        alerts_by_domain.setdefault(alert.domain, []).append(
            {
                "at": _iso(alert.at),
                "kind": alert.kind,
                "title": alert.title,
                "detail": alert.detail,
                "read": alert.read,
            }
        )

    def hub(node_id: str, label: str, group: str) -> str:
        nodes.setdefault(node_id, {"id": node_id, "label": label, "group": group})
        return node_id

    # One query each for companies and posts; score and evidence live on the lead rows.
    stored = await gtm.storage.get_companies()
    posts_by_domain: dict[str, list[Any]] = {}
    for post in await watch.posts():
        posts_by_domain.setdefault(post.domain, []).append(post)
    for lead in await gtm.leads.all_leads():
        company = stored.get(lead.domain)
        if company is None:
            continue
        score = gtm.leads.score_of(lead)
        evidence = gtm.leads.evidence_of(lead)
        posts = posts_by_domain.get(lead.domain, [])
        cid = f"company:{lead.domain}"
        nodes[cid] = {
            "id": cid,
            "label": company.name[:40],
            "group": "company",
            "tier": lead.tier or "-",
            "stage": lead.stage,
            "score": lead.score or 0,
            "new": any(p.id in new_post_ids for p in posts),
            "details": {
                "name": company.name,
                "domain": lead.domain,
                "tier": lead.tier,
                "score": lead.score,
                "stage": lead.stage,
                "coverage": score.coverage if score else None,
                "disqualified": score.disqualified if score else None,
                "flags": score.flags if score else [],
                "reasons": [{"rule": r.rule, "points": r.points} for r in score.reasons]
                if score
                else [],
                "evidence": [e.fact for e in evidence][:12],
                "posts": [
                    {
                        "title": p.title,
                        "url": p.url,
                        "new": p.id in new_post_ids,
                        "seen": _iso(p.first_seen),
                        "signals": json.loads(p.signals_json),
                    }
                    for p in posts[:10]
                ],
                "alerts": alerts_by_domain.get(lead.domain, [])[:10],
            },
        }
        if (membership := groups.get(lead.domain)) is not None:
            edges.append(
                {
                    "from": cid,
                    "to": hub(
                        f"group:{membership.group_id}", membership.group_name, "dealer_group"
                    ),
                    "label": "part of",
                }
            )
        for location in company.locations[:1]:
            if location.region or location.country:
                label = location.region or location.country or ""
                edges.append(
                    {
                        "from": cid,
                        "to": hub(f"state:{label}", label, "state"),
                        "label": "located in",
                    }
                )
        for tech in company.tech_stack:
            group = "vendor" if tech.category in {"photo_vendor", "spin_360"} else "platform"
            edges.append(
                {"from": cid, "to": hub(f"{group}:{tech.name}", tech.name, group), "label": "uses"}
            )
        for kind in sorted(
            {e.kind for e in evidence if e.kind in {"hiring", "expansion", "pain_point"}}
        ):
            edges.append(
                {
                    "from": cid,
                    "to": hub(f"signal:{kind}", kind.replace("_", " "), "signal"),
                    "label": "signal",
                }
            )
        for post in posts[:6]:
            pid = f"post:{post.id}"
            nodes[pid] = {
                "id": pid,
                "label": post.title[:32] + ("…" if len(post.title) > 32 else ""),
                "group": "post",
                "new": post.id in new_post_ids,
                "details": {
                    "title": post.title,
                    "url": post.url,
                    "seen": _iso(post.first_seen),
                    "signals": json.loads(post.signals_json),
                    "flags": json.loads(post.flags_json),
                },
            }
            edges.append({"from": cid, "to": pid, "label": "posted"})

    companies = [n for n in nodes.values() if n["group"] == "company"]
    return {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "nodes": list(nodes.values()),
        "edges": edges,
        "alerts": [
            {"domain": a.domain, "at": _iso(a.at), "kind": a.kind, "title": a.title, "read": a.read}
            for a in await watch.alerts(limit=100)
        ],
        "stats": {
            "companies": len(companies),
            "tiers": dict(sorted(Counter(n["tier"] for n in companies).items())),
            "stages": dict(Counter(n["stage"] for n in companies)),
            "posts": sum(1 for n in nodes.values() if n["group"] == "post"),
            "unread_alerts": len(unread),
        },
    }


def _iso(timestamp: float | None) -> str | None:
    if timestamp is None:
        return None
    return datetime.fromtimestamp(timestamp, UTC).isoformat(timespec="minutes")


def render_html(graph: dict[str, Any]) -> str:
    template = files("spyne_gtm.monitor").joinpath(TEMPLATE).read_text(encoding="utf-8")
    # "</" inside a script block could close it; escape it so data stays data.
    data = json.dumps(graph, ensure_ascii=False).replace("</", "<\\/")
    return template.replace("/*__GRAPH_DATA__*/null", data)


def write_graph(graph: dict[str, Any], path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_html(graph), encoding="utf-8")
    return path
