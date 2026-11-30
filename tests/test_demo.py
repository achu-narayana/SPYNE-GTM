"""The demo script end to end: real browser, invented local sites, real pipeline."""

import sys
from pathlib import Path

import pytest
import structlog

from conftest import PROJECT_ROOT
from spyne_gtm.core.config import AppConfig
from spyne_gtm.core.log import configure_logging
from spyne_gtm.core.models import JobStatus
from spyne_gtm.pipelines.batch import run_batch
from spyne_gtm.pipelines.runtime import build_services

sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

from demo_audit import local_overrides, run_local
from demo_sites import DEALERS, serve_dealers

pytestmark = [
    pytest.mark.browser,
    pytest.mark.filterwarnings("ignore::pytest.PytestUnraisableExceptionWarning"),
    pytest.mark.filterwarnings("ignore:unclosed database:ResourceWarning"),
]


def test_demo_reads_back_what_the_sites_contain(capfd: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO")
    try:
        results = run_local()
    finally:
        structlog.reset_defaults()
    output = capfd.readouterr()
    assert output.out == ""  # standard output stays free for results
    assert '"event": "route_step"' in output.err
    assert [r.status for r in results] == [JobStatus.SUCCEEDED] * len(DEALERS)
    for dealer, result in zip(DEALERS, results, strict=True):
        company = result.company
        assert company is not None
        assert company.name == dealer.name
        assert company.inventory_count == dealer.inventory
        audit = company.photo_audit
        assert audit is not None
        assert audit.avg_photos_per_vdp == dealer.photos
        assert audit.median_image_width == dealer.width
        assert (audit.has_360, audit.has_video) == (dealer.spin, dealer.video)
        assert company.tech_stack
        assert len(result.contacts) == 2
        assert [s.type.value for s in result.signals] == ["hiring"]
        assert "](" not in result.signals[0].text


async def test_batch_audits_run_in_parallel_and_resume(
    fast_config: AppConfig, tmp_path: Path
) -> None:
    fast_config.settings.llm.enabled = False
    with serve_dealers() as port:
        path = tmp_path / "dealers.csv"
        rows = [f"http://{dealer.host}:{port}/" for dealer in DEALERS]
        path.write_text("\n".join(["url", *rows]), encoding="utf-8")
        async with build_services(fast_config, overrides=local_overrides()) as services:
            first = await run_batch(services, "dealer_site_audit", path, concurrency=3)
            second = await run_batch(services, "dealer_site_audit", path, concurrency=3)
            for dealer, report in zip(DEALERS, first, strict=True):
                assert report.outcome.status is JobStatus.SUCCEEDED, report.outcome.reason
                company = await services.storage.get_company(dealer.host)
                assert company is not None
                assert company.inventory_count == dealer.inventory
                assert company.photo_audit is not None
                assert company.photo_audit.avg_photos_per_vdp == dealer.photos
            assert len(await services.storage.list_signals()) == len(DEALERS)
    assert all(report.resumed for report in second)
