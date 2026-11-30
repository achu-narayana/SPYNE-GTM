import json

import pytest

from dealer_site import fixture_page
from spyne_gtm.collectors.classify import classify_page
from spyne_gtm.core.compliance import ComplianceGuard, StaticDoNotContact
from spyne_gtm.core.config import AppConfig, ConfigError, load_config
from spyne_gtm.core.models import CollectOutcome, NetworkResponse
from spyne_gtm.extractors.contact_extractor import extract_contacts, social_links
from spyne_gtm.extractors.css_schemas import extract_with_css, load_schemas
from spyne_gtm.extractors.pages import PageType, classify_url
from spyne_gtm.extractors.structured import json_ld, of_type
from spyne_gtm.extractors.tech_stack import detect_tech
from spyne_gtm.extractors.vehicle_page import aggregate_photo_audit, analyze_vdp, estimate_inventory

BASE = "https://dealer.test"
VDP = f"{BASE}/used/2021-honda-civic-0"


@pytest.mark.parametrize(
    ("url", "text", "expected"),
    [
        ("/used-vehicles/", "", PageType.INVENTORY),
        ("/searchused.aspx", "", PageType.INVENTORY),
        ("/x", "Shop Inventory", PageType.INVENTORY),
        ("/used/2021-honda-civic-123", "", PageType.VDP),
        ("/vehicle-details/used-1HGCM82633A004352", "", PageType.VDP),
        ("/inventory/used/2019/ford/f-150", "", PageType.VDP),
        ("/meet-our-staff", "", PageType.TEAM),
        ("/join-our-team", "", PageType.CAREERS),
        ("/employment.htm", "", PageType.CAREERS),
        ("/about-us", "", PageType.ABOUT),
        ("/contact-us", "", PageType.CONTACT),
        ("/blog/2021-year-in-review", "", PageType.OTHER),
        ("/steamboat", "", PageType.OTHER),
    ],
)
def test_classify_url(url: str, text: str, expected: PageType) -> None:
    assert classify_url(BASE + url, text) is expected


@pytest.mark.parametrize(
    ("status", "html", "error", "expected"),
    [
        (200, "<h1>Hi</h1><p>A small but completely real page of text here.</p>", "", "ok"),
        (429, "", "", "rate_limited"),
        (403, "<p>no</p>", "", "blocked"),
        (503, "<title>Just a moment...</title>", "", "blocked"),
        (200, "<div class='cf-chl-widget'></div><p>checking</p>", "", "blocked"),
        (200, "<script src='/challenge-platform/x'></script><p>" + "car " * 300, "", "ok"),
        (500, "<p>oops</p>", "", "error"),
        (404, "<p>gone</p>", "", "error"),
        (None, "", "net::ERR_NAME_NOT_RESOLVED", "error"),
        (
            200,
            "<div></div><script>var a = 'lots of script text, not visible';</script>",
            "",
            "incomplete",
        ),
        (200, "", "Wait condition failed: timeout", "incomplete"),
    ],
)
def test_classify_page(status: int | None, html: str, error: str, expected: str) -> None:
    assert classify_page(status, html, error=error)[0] == CollectOutcome(expected)


def test_missing_selector_is_incomplete() -> None:
    outcome, reason = classify_page(
        200, "<p>" + "text " * 20 + "</p>", expected_selectors=["p", ".card"]
    )
    assert outcome is CollectOutcome.INCOMPLETE
    assert reason == "missing selectors: .card"


def test_json_ld_handles_graphs_and_broken_blocks() -> None:
    html = (
        '<script type="application/ld+json">{broken</script>'
        '<script type="application/ld+json">{"@graph":[{"@type":["Car","Product"]}]}</script>'
    )
    assert len(of_type(json_ld(html), "car")) == 1


def test_home_page_contacts(guard: ComplianceGuard) -> None:
    data = extract_contacts(fixture_page("index.html", f"{BASE}/"), "dealer.test", guard)
    assert data.name == "Test Motors"
    assert data.phone == "+1 512 555 0100"
    assert sorted(data.emails) == ["info@dealer.test", "sales@dealer.test", "service@dealer.test"]
    assert data.socials == {
        "facebook": "https://www.facebook.com/testmotors",
        "instagram": "https://www.instagram.com/testmotors",
        "linkedin": "https://www.linkedin.com/company/test-motors",
    }
    assert [(loc.city, loc.region) for loc in data.locations] == [("Austin", "TX")]
    assert data.people == []


def test_team_page_keeps_no_personal_details(guard: ComplianceGuard) -> None:
    data = extract_contacts(
        fixture_page("staff.html", f"{BASE}/meet-our-staff"), "dealer.test", guard
    )
    assert data.phone is None
    assert data.emails == []
    assert [(p.name, p.title) for p in data.people] == [
        ("Jane Example", "Inventory Manager"),
        ("Sam Sample", "BDC Manager, direct [phone removed]"),
    ]
    assert "555-0" not in json.dumps([p.model_dump(mode="json") for p in data.people])


def test_suppressed_person_is_not_returned(config: AppConfig) -> None:
    guard = ComplianceGuard(
        config.settings.compliance,
        config.sources,
        do_not_contact=StaticDoNotContact(["name:Jane Example"]),
    )
    page = fixture_page("staff.html", f"{BASE}/meet-our-staff")
    assert [p.name for p in extract_contacts(page, "dealer.test", guard).people] == ["Sam Sample"]


def test_social_links_skip_widgets() -> None:
    assert social_links(
        [
            "https://twitter.com/intent/tweet?x=1",
            "https://facebook.com/",
            "https://www.youtube.com/watch?v=1",
            "https://notfacebook.com/page",
            "https://x.com/dealer",
        ]
    ) == {"twitter": "https://x.com/dealer"}


def test_tech_detection(config: AppConfig) -> None:
    fingerprints = config.fingerprints.fingerprints
    home = detect_tech(fixture_page("index.html", f"{BASE}/"), fingerprints)
    assert [h.name for h in home] == ["WordPress"]  # social links are not embedded tech
    vdp = {h.name: h for h in detect_tech(fixture_page("vdp_full.html", VDP), fingerprints)}
    assert set(vdp) == {"Impel (SpinCar)", "YouTube"}
    assert vdp["Impel (SpinCar)"].evidence == "https://cdn.spincar.com/viewer/123"


def test_tech_from_network_and_named_vendors() -> None:
    page = fixture_page(
        "vdp_empty.html",
        VDP,
        network=[NetworkResponse(url="https://media.photo-vendor.io/a.js")],
    )
    hits = detect_tech(page, [], vendor_names=["Photo Vendor", "Absent Co", "io"])
    assert [(h.name, h.category) for h in hits] == [("Photo Vendor", "named_vendor")]


def test_fingerprints_ship_unverified_and_reject_blank(config: AppConfig) -> None:
    assert not any(f.verified for f in config.fingerprints.fingerprints)
    path = config.root / "config" / "fingerprints.yaml"
    path.write_text("fingerprints: [{name: X, category: cms, hosts: ['']}]", encoding="utf-8")
    with pytest.raises(ConfigError, match="non-blank"):
        load_config(path.parent)


def test_photo_audit(config: AppConfig) -> None:
    fingerprints = config.fingerprints.fingerprints
    full = analyze_vdp(fixture_page("vdp_full.html", VDP), fingerprints)
    names = [u.split("/")[-1].split("?")[0] for u in full.photo_urls]
    # logo, placeholder gif, duplicate size and the "similar vehicles" photo are excluded
    assert names == ["car-a.png", "car-b.png", "car-c.png"]
    assert full.has_360
    assert full.has_video
    empty = analyze_vdp(fixture_page("vdp_empty.html", VDP + "-1"), fingerprints)
    assert empty.photo_urls == []
    assert empty.has_placeholder
    assert not empty.has_360
    assert not empty.has_video  # a channel link is not an embedded video
    audit = aggregate_photo_audit([full, empty])
    assert audit.avg_photos_per_vdp == 1.5
    assert (audit.vdps_sampled, audit.vdps_with_photos) == (2, 1)
    assert audit.sample_photo_urls == full.photo_urls[:4]  # links a person can open
    assert audit.has_360
    assert audit.median_image_width is None  # nothing was measured without a browser


def test_no_samples_means_unknown() -> None:
    assert aggregate_photo_audit([]).model_dump(
        exclude={"sample_vdp_urls", "sample_photo_urls"}
    ) == {
        name: None
        for name in (
            "avg_photos_per_vdp",
            "has_360",
            "has_video",
            "vdps_sampled",
            "vdps_with_photos",
            "median_image_width",
            "median_image_height",
        )
    }


def test_json_ld_images_used_when_dom_has_fewer() -> None:
    html = (
        '<script type="application/ld+json">{"@type":"Car","image":'
        '["/p/1.jpg",{"url":"/p/2.jpg"}]}</script>'
    )
    page = fixture_page("vdp_empty.html", VDP, html=html)
    assert analyze_vdp(page).photo_urls == [f"{BASE}/p/1.jpg", f"{BASE}/p/2.jpg"]


@pytest.mark.parametrize(
    ("html", "network", "expected"),
    [
        (
            '<script type="application/ld+json">{"@type":"ItemList","numberOfItems":"31"}</script>',
            None,
            (31, "json_ld"),
        ),
        ("<p>9 cars</p>", '{"data":{"totalCount":48}}', (48, "network_json")),
        ("<p>Showing 1,204 used vehicles</p>", None, (1204, "page_text")),
        ("<p>$25,000 cars from 2021 models</p>", None, None),
        # Seen on a real Austin dealer site (2026-11-30).
        ("<p>157 records matched your criteria. Records 1 - 20</p>", None, (157, "page_text")),
        ("<p>Showing 42 results found</p>", None, (42, "page_text")),
        ("<p>Call 512 records today</p>", None, None),
        ("<p>Austin, TX 78728 Cars For Sale - 31 vehicles found</p>", None, (31, "page_text")),
        ("<p>99999 vehicles sold since 1980</p>", None, None),
    ],
)
def test_inventory_estimate(
    html: str, network: str | None, expected: tuple[int, str] | None
) -> None:
    responses = [NetworkResponse(url=f"{BASE}/api/inventory", body=network)] if network else []
    page = fixture_page("inventory.html", f"{BASE}/inventory", html=html, network=responses)
    estimate = estimate_inventory(page)
    assert (estimate and (estimate.count, estimate.method)) == expected


def test_inventory_only_on_inventory_pages() -> None:
    page = fixture_page("index.html", f"{BASE}/about", html="<p>500 cars sold</p>")
    assert estimate_inventory(page) is None


def test_css_schema_extraction() -> None:
    html = (
        '<div itemscope itemtype="https://schema.org/Car"><h2 itemprop="name">2020 Kia Rio</h2>'
        '<meta itemprop="price" content="9000">'
        '<a itemprop="url" href="/used/2020-kia-rio">x</a></div>'
    )
    page = fixture_page("inventory.html", f"{BASE}/inventory", html=html)
    result = extract_with_css(page)
    assert result == (
        "schema_org_vehicle_microdata",
        [{"title": "2020 Kia Rio", "price": "9000", "url": "/used/2020-kia-rio"}],
    )
    assert extract_with_css(fixture_page("index.html", f"{BASE}/")) is None
    assert all(schema.verified_on is None for schema in load_schemas())


@pytest.mark.parametrize(
    ("url", "kind"),
    [
        ("https://a.com/cars/d3d4c760-3664-4ec1-93ea-232f66c03550", "vdp"),
        ("https://a.com/vdp/22590625/Used-2012-Ford-Focus-SE-for-sale-in-Austin-TX", "vdp"),
        ("https://a.com/vehicle/1234567", "vdp"),
        ("https://a.com/inventory?clearall=1&type=SUV", "inventory"),
        ("https://a.com/cars/2", "other"),
        ("https://a.com/inventory/page-12", "inventory"),
    ],
)
def test_vehicle_pages_by_id(url: str, kind: str) -> None:
    assert classify_url(url) == kind
