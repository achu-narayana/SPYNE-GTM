"""Which pages the crawl visits first, on a listing shaped like a real DealerCenter site."""

from collections.abc import Sequence

from spyne_gtm.collectors.frontier import crawl_frontier
from spyne_gtm.core.config import AppConfig
from spyne_gtm.core.models import CollectOutcome, FetchedPage, PageLink

SITE = "https://dealer.example"
FILTERS = [f"/inventory?clearall=1&type={t}" for t in ("SUV", "Sedan", "Truck", "Coupe", "Van")]
CARS = [f"/vdp/2259{n:04d}/Used-2012-Ford-Focus-SE-for-sale" for n in range(6)]


def page(url: str, links: Sequence[str] = ()) -> FetchedPage:
    return FetchedPage(
        url=url,
        final_url=url,
        outcome=CollectOutcome.OK,
        collector="fake",
        links=[PageLink(url=SITE + link, text="") for link in links],
    )


async def fake_fetch(urls: Sequence[str]) -> list[FetchedPage]:
    pages = []
    for url in urls:
        path = url.removeprefix(SITE)
        if path in ("", "/"):
            pages.append(page(url, ["/inventory"]))
        elif path == "/inventory":
            # Every car is linked several times, as "?mode=photos" and similar.
            modes = [f"{car}?mode={m}" for car in CARS for m in ("photos", "inquiry")]
            pages.append(page(url, [*FILTERS, *CARS, *modes]))
        else:
            pages.append(page(url))
    return pages


async def test_cars_come_before_filter_variants(config: AppConfig) -> None:
    crawl = config.settings.crawl.model_copy(
        update={"max_pages_per_domain": 8, "vdp_sample_size": 4, "concurrency": 1, "max_depth": 2}
    )
    pages = await crawl_frontier(fake_fetch, crawl, SITE + "/")
    paths = [p.url.removeprefix(SITE) for p in pages]
    cars = [p for p in paths if p.startswith("/vdp/")]
    assert len(cars) == 4  # the sample size, each a different car
    assert len({c.split("?")[0] for c in cars}) == 4
    first_filter = next((i for i, p in enumerate(paths) if "type=" in p), len(paths))
    assert all(paths.index(c) < first_filter for c in cars)
