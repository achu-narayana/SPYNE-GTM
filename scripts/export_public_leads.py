"""Exports the real dealers audited on this machine for the hosted demo.

    python scripts/export_public_leads.py            -> data_public/dealers.jsonl

Public business data only, read from each dealer's own website: company name, website,
location, business phone, company mailboxes (info@, sales@ ... never a person's address),
company social pages, technology, inventory size and the photo audit, each with its source
link. Publicly named Spyne customers and invented .test dealers are left out.
"""

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data_public" / "dealers.jsonl"


async def export() -> int:
    from spyne_gtm.core.config import load_config
    from spyne_gtm.sales.services import gtm_services

    config = load_config(ROOT / "config")
    customers_file = ROOT / "config" / "customers.txt"
    customers = {
        domain.lower().removeprefix("www.")
        for line in customers_file.read_text(encoding="utf-8").splitlines()
        if (domain := line.split("#", 1)[0].strip())
    }
    lines = []
    async with gtm_services(config, local_crm=True) as gtm:
        for lead in await gtm.leads.all_leads():
            domain = lead.domain
            if domain.endswith(".test") or domain in customers:
                continue
            company = await gtm.storage.get_company(domain)
            if company is None:
                continue
            company = company.model_copy(
                update={"emails": [e for e in company.emails if gtm.guard.is_generic_email(e)]}
            )
            signals = await gtm.storage.list_signals(domain)
            lines.append(
                json.dumps(
                    {
                        "company": company.model_dump(mode="json"),
                        "signals": [s.model_dump(mode="json") for s in signals],
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                )
            )
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("\n".join(sorted(lines)) + "\n", encoding="utf-8")
    return len(lines)


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT / "src"))
    print(f"exported {asyncio.run(export())} dealers to {OUT.relative_to(ROOT)}")
