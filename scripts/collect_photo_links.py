"""Adds photo links to dealers that were audited before photo links were kept.

    python scripts/collect_photo_links.py [--limit N]

For each real dealer with sampled vehicle pages but no photo links, it re-reads up to three
of those pages (robots.txt, the blocklist, the crawler contact and per-site delays apply)
and keeps a few photo addresses per page. Pages that build their gallery with JavaScript may
show no photos here; those dealers keep their measured counts without links.
"""

import argparse
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


async def collect(limit: int | None) -> dict[str, int]:
    from spyne_gtm.core.config import load_config
    from spyne_gtm.core.models import CollectOutcome, FetchedPage
    from spyne_gtm.extractors.vehicle_page import analyze_vdp, sample_photos
    from spyne_gtm.monitor.fetch import Page, PoliteFetcher
    from spyne_gtm.sales.services import gtm_services

    config = load_config(ROOT / "config")
    counts = {"dealers": 0, "with_photos": 0, "pages_refused": 0}
    async with gtm_services(config, local_crm=True) as gtm:
        fetcher = PoliteFetcher(config, gtm.guard)
        semaphore = asyncio.Semaphore(4)  # different sites in parallel; one site stays serial

        async def one(domain: str) -> None:
            company = await gtm.storage.get_company(domain)
            audit = company.photo_audit if company else None
            if company is None or audit is None or not audit.sample_vdp_urls:
                return
            if audit.sample_photo_urls:
                return
            async with semaphore:
                pages = []
                for url in audit.sample_vdp_urls[:3]:
                    got = await fetcher.get(url)
                    if not isinstance(got, Page) or got.status != 200:
                        counts["pages_refused"] += 1
                        continue
                    fetched = FetchedPage(
                        url=url,
                        final_url=got.url,
                        outcome=CollectOutcome.OK,
                        status_code=got.status,
                        html=got.text,
                        collector="photo-links",
                    )
                    pages.append(analyze_vdp(fetched))
            counts["dealers"] += 1
            photos = sample_photos(pages)
            if not photos:
                return
            counts["with_photos"] += 1
            updated = company.model_copy(
                update={"photo_audit": audit.model_copy(update={"sample_photo_urls": photos})}
            )
            await gtm.storage.save_company(updated)

        try:
            domains = [
                lead.domain
                for lead in await gtm.leads.all_leads()
                if not lead.domain.endswith(".test")
            ][: limit or None]
            await asyncio.gather(*(one(d) for d in domains))
        finally:
            await fetcher.aclose()
    return counts


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT / "src"))
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=None)
    print(asyncio.run(collect(parser.parse_args().limit)))
