"""Builds two lists: dealers Spyne publicly names as customers, and lookalike prospects.

    python scripts/spyne_lists.py customers   # find the websites of publicly named customers
    python scripts/spyne_lists.py discover    # find candidate lookalike dealers (Exa search)
    # audit both lists with the crawler (see the printed command), then:
    python scripts/spyne_lists.py finalize    # score, check mail servers, write the CSVs

Output folder: data/lists/. "Verified email" here means a general business mailbox
(sales@, info@ ...) published on the dealer's own website, whose domain accepts mail (MX).
No personal emails, no probe messages. Customers are excluded from outreach.
"""

import asyncio
import csv
import json
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "lists"

# Named on spyne.ai (case studies and the logo wall), read 2026-11-30.
CUSTOMERS = [
    (
        "Royal Family Motors",
        "North Canton, OH",
        "https://www.spyne.ai/case-study/royal-family-motors",
    ),
    (
        "Don Hewlett Chevrolet Buick",
        "Georgetown, TX",
        "https://www.spyne.ai/case-study/don-hewlett",
    ),
    ("Feldmann Imports", "Minnesota", "https://www.spyne.ai/case-study/feldmann-imports"),
    ("Paragon Honda", "New York", "https://www.spyne.ai/case-study/paragon-honda"),
    (
        "McGrath Acura of Westmont",
        "Westmont, IL",
        "https://www.spyne.ai/case-study/mcgrath-acura-of-westmont",
    ),
    ("Bob King Mazda", "North Carolina", "https://www.spyne.ai/case-study/bob-king-mazda"),
    ("Midwest Dealer Group", "", "https://www.spyne.ai/case-study/midwest-dealer-group"),
    ("Patriot Subaru", "", "https://www.spyne.ai/case-study/patriot-subaru"),
    ("Runde Auto Group", "", "https://www.spyne.ai/case-study/runde-auto-group"),
    ("Asbury Automotive Group", "", "https://www.spyne.ai/ (logo)"),
    ("Clay Cooley Auto Group", "Texas", "https://www.spyne.ai/ (logo)"),
    ("Darrow Automotive Group", "", "https://www.spyne.ai/ (logo)"),
    ("Performance Automotive Network", "", "https://www.spyne.ai/ (logo)"),
    ("Flexicar", "Spain", "https://www.spyne.ai/case-study/flexicar"),
    ("Carsa", "United Kingdom", "https://www.spyne.ai/ (logo)"),
    ("Van Mossel", "Netherlands", "https://www.spyne.ai/ (logo)"),
]

CITIES = [
    "Houston TX",
    "Dallas TX",
    "San Antonio TX",
    "Phoenix AZ",
    "Atlanta GA",
    "Charlotte NC",
    "Nashville TN",
    "Columbus OH",
    "Indianapolis IN",
    "Denver CO",
    "Tampa FL",
    "Orlando FL",
    "Jacksonville FL",
    "Kansas City MO",
    "St. Louis MO",
    "Oklahoma City OK",
    "Louisville KY",
    "Raleigh NC",
    "Salt Lake City UT",
    "Las Vegas NV",
    "Sacramento CA",
    "Milwaukee WI",
    "Omaha NE",
    "Birmingham AL",
    "Richmond VA",
    "Grand Rapids MI",
    "Des Moines IA",
]


def config_and_exa() -> tuple[Any, Any]:
    from spyne_gtm.core.config import load_config
    from spyne_gtm.research.exa import ExaClient

    config = load_config(ROOT / "config")
    if config.secrets.exa_api_key is None:
        sys.exit("EXA_API_KEY is not set in .env")
    return config, ExaClient(config.secrets.exa_api_key)


def site_of(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower().removeprefix("www.")
    return host


def usable(host: str) -> bool:
    from spyne_gtm.core.compliance import platform_for_host
    from spyne_gtm.pipelines.dealer_discovery import is_not_dealer

    blocked = (
        "spyne.ai",
        "facebook.com",
        "linkedin.com",
        "instagram.com",
        "youtube.com",
        "dealerrater.com",
        "autotrader.com",
        "cargurus.com",
        "carfax.com",
        "yelp.com",
    )
    return (
        bool(host)
        and not is_not_dealer(host)
        and not platform_for_host(host)
        and not any(host == b or host.endswith("." + b) for b in blocked)
    )


async def find_customers() -> None:
    _, exa = config_and_exa()
    rows = []
    try:
        for name, place, source in CUSTOMERS:
            results = await exa.search(
                f"{name} {place} car dealership official website", num_results=5
            )
            words = [w.lower() for w in name.replace("&", " ").split() if len(w) > 3]
            pick = next(
                (
                    r
                    for r in results
                    if usable(site_of(r.url))
                    and any(w in site_of(r.url) or w in (r.title or "").lower() for w in words)
                ),
                None,
            )
            rows.append(
                {
                    "name": name,
                    "location": place,
                    "website": f"https://{site_of(pick.url)}/" if pick else "",
                    "matched_title": (pick.title or "")[:100] if pick else "",
                    "spyne_source": source,
                }
            )
            print(f"{name:35} -> {rows[-1]['website'] or 'not found'}")
    finally:
        await exa.aclose()
    write_csv(OUT / "customers_sites.csv", rows)
    (ROOT / "config" / "customers.txt").write_text(
        "# Dealers publicly named as Spyne customers (spyne.ai, 2026-11-30).\n"
        "# Excluded from outreach.\n"
        + "".join(f"{site_of(r['website'])}  # {r['name']}\n" for r in rows if r["website"]),
        encoding="utf-8",
    )
    print(f"wrote {OUT / 'customers_sites.csv'} and config/customers.txt")


async def discover(target: int = 150) -> None:
    _, exa = config_and_exa()
    known = set(site_of(r["website"]) for r in read_csv(OUT / "customers_sites.csv"))
    seen: dict[str, dict[str, str]] = {}
    try:
        for city in CITIES:
            if len(seen) >= target:
                break
            results = await exa.search(f"independent used car dealership {city}", num_results=10)
            for r in results:
                host = site_of(r.url)
                if usable(host) and host not in known and host not in seen:
                    seen[host] = {
                        "url": f"https://{host}/",
                        "name": (r.title or host)[:100],
                        "query_city": city,
                    }
            print(f"{city:20} candidates so far: {len(seen)}")
    finally:
        await exa.aclose()
    rows = list(seen.values())[:target]
    write_csv(OUT / "candidates.csv", rows)
    customers = [
        {"url": r["website"]} for r in read_csv(OUT / "customers_sites.csv") if r["website"]
    ]
    write_csv(OUT / "audit_input.csv", customers + [{"url": r["url"]} for r in rows])
    print(f"wrote {len(rows)} candidates; audit list: {OUT / 'audit_input.csv'}")


async def finalize(top: int = 100) -> None:
    from spyne_gtm.core.config import load_config
    from spyne_gtm.sales.mailcheck import check_domain
    from spyne_gtm.sales.services import gtm_services

    config = load_config(ROOT / "config")
    customers = read_csv(OUT / "customers_sites.csv")
    candidates = {site_of(r["url"]) for r in read_csv(OUT / "candidates.csv")}
    async with gtm_services(config, local_crm=True) as gtm:
        await gtm.leads.adopt_companies()
        await gtm.leads.score_all(gtm.rules)
        checks: dict[str, Any] = {}

        async def mail_for(domain: str) -> tuple[list[str], str]:
            company = await gtm.storage.get_company(domain)
            emails = [
                e for e in (company.emails if company else []) if gtm.guard.is_generic_email(e)
            ]
            ok = []
            for email in emails:
                mail_domain = email.rpartition("@")[2]
                if mail_domain not in checks:
                    checks[mail_domain] = await check_domain(mail_domain)
                if checks[mail_domain].accepts_mail:
                    ok.append(email)
            return ok, "; ".join(
                f"{d}: {c.detail}"
                for d, c in checks.items()
                if any(e.endswith("@" + d) for e in emails)
            )

        customer_rows = []
        for row in customers:
            domain = site_of(row["website"]) if row["website"] else ""
            company = await gtm.storage.get_company(domain) if domain else None
            emails, mx = await mail_for(domain) if domain else ([], "")
            loc = company.locations[0] if company and company.locations else None
            customer_rows.append(
                {
                    "name": row["name"],
                    "website": row["website"],
                    "city": loc.city if loc else "",
                    "state": loc.region if loc else row["location"],
                    "phone": company.phone if company else "",
                    "verified_emails": ", ".join(emails),
                    "mail_check": mx,
                    "audited": bool(company and company.confidence > 0.2),
                    "spyne_source": row["spyne_source"],
                }
            )
        prospects = []
        for lead in await gtm.leads.all_leads():
            if lead.domain not in candidates or lead.stage == "disqualified" or not lead.tier:
                continue
            company = await gtm.storage.get_company(lead.domain)
            if company is None:
                continue
            emails, mx = await mail_for(lead.domain)
            if not emails:
                continue
            score = await gtm.leads.score(lead.domain)
            audit = company.photo_audit
            loc = company.locations[0] if company.locations else None
            prospects.append(
                {
                    "name": company.name,
                    "website": f"https://{lead.domain}/",
                    "tier": lead.tier,
                    "score": lead.score,
                    "city": loc.city if loc else "",
                    "state": loc.region if loc else "",
                    "phone": company.phone or "",
                    "verified_emails": ", ".join(emails),
                    "mail_check": mx,
                    "photos_per_vehicle": audit.avg_photos_per_vdp if audit else "",
                    "has_360": audit.has_360 if audit else "",
                    "inventory": company.inventory_count or "",
                    "why": "; ".join(
                        f"{r.rule} (+{r.points})" for r in (score.reasons if score else [])
                    ),
                }
            )
    prospects.sort(key=lambda r: (-int(r["score"] or 0), str(r["name"])))
    write_csv(OUT / "spyne_customers.csv", customer_rows)
    write_csv(OUT / "lookalike_prospects.csv", prospects[:top])
    summary = {
        "customers": len(customer_rows),
        "customers_with_verified_email": sum(bool(r["verified_emails"]) for r in customer_rows),
        "prospects_with_verified_email": len(prospects),
        "written": min(top, len(prospects)),
    }
    print(json.dumps(summary, indent=2))


def write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = list(rows[0]) if rows else ["empty"]
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def read_csv(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


if __name__ == "__main__":
    step = sys.argv[1] if len(sys.argv) > 1 else ""
    actions = {"customers": find_customers, "discover": discover, "finalize": finalize}
    if step not in actions:
        sys.exit(__doc__)
    asyncio.run(actions[step]())
