"""Photo, 360 and video signals from vehicle detail pages, and inventory size.

Counts are estimates from what the page exposed. Galleries that load images only
on interaction can be under-counted.
"""

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from statistics import median
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup, Tag

from spyne_gtm.core.config import Fingerprint
from spyne_gtm.core.models import FetchedPage, PhotoAudit
from spyne_gtm.extractors.pages import PageType, classify_url
from spyne_gtm.extractors.structured import VEHICLE_TYPES, json_ld, of_type
from spyne_gtm.extractors.tech_stack import detect_tech

MIN_PHOTO_WIDTH = 300
_NOT_PHOTO = re.compile(
    r"logo|icon|sprite|badge|banner|avatar|button|pixel|spacer|tracking|favicon|carfax|autocheck"
    r"|\.svg(?:$|\?)|\.gif(?:$|\?)",
    re.IGNORECASE,
)
_PLACEHOLDER = re.compile(
    r"no[-_]?(?:photo|image|pic)|coming[-_]?soon|placeholder|photo[-_]?unavailable|stock[-_]?photo",
    re.IGNORECASE,
)
_GALLERY = re.compile(r"gallery|carousel|slider|slideshow|swiper|photos|media-viewer", re.I)
_RELATED = re.compile(r"similar|related|recommend|also[-_ ]?view|recently", re.IGNORECASE)
_RESIZE_PARAMS = frozenset(
    {"w", "h", "width", "height", "q", "quality", "fit", "resize", "size", "format", "auto", "dpr"}
)
_SPIN = re.compile(
    r"(?:spin[-_]?360|360[-_]?(?:spin|view|viewer|photo|tour|walkaround)|/360/|exterior360)",
    re.IGNORECASE,
)
_SPIN_LABEL = re.compile(r"360\s*(?:°|º|degree|view|spin|walk|tour|photo)", re.IGNORECASE)


@dataclass
class VdpPhotos:
    url: str
    photo_urls: list[str] = field(default_factory=list)
    has_placeholder: bool = False
    has_360: bool = False
    has_video: bool = False
    dimensions: list[tuple[int, int]] = field(default_factory=list)


@dataclass(frozen=True)
class InventoryEstimate:
    count: int
    method: str  # "json_ld", "network_json" or "page_text"
    evidence: str


def _photo_key(url: str) -> str:
    """Identity of a picture regardless of the size it was requested at."""
    parts = urlsplit(url)
    query = urlencode(
        [(k, v) for k, v in parse_qsl(parts.query) if k.lower() not in _RESIZE_PARAMS]
    )
    return urlunsplit(("", parts.netloc.lower(), parts.path, query, ""))


def _int(value: Any) -> int | None:
    try:
        return int(str(value).removesuffix("px"))
    except ValueError:
        return None


def _source_of(image: Tag) -> str | None:
    # Lazy-load attributes come first because src often holds a placeholder.
    for attribute in ("data-src", "data-lazy-src", "data-original", "data-lazy", "src"):
        value = str(image.get(attribute) or "").strip()
        if value and not value.startswith("data:"):
            return value
    srcset = str(image.get("srcset") or image.get("data-srcset") or "").strip()
    return srcset.split(",")[-1].split()[0] if srcset else None


def _inside(element: Tag, pattern: re.Pattern[str]) -> bool:
    for node in (element, *element.parents):
        if node.name in {"body", "html"}:
            break
        label = f"{' '.join(node.get('class') or [])} {node.get('id') or ''}"
        if pattern.search(label):
            return True
    return False


def _ld_images(page: FetchedPage) -> list[str]:
    urls: list[str] = []
    for node in of_type(json_ld(page.html), VEHICLE_TYPES, "Product"):
        images = node.get("image")
        for image in images if isinstance(images, list) else [images]:
            value = (
                image.get("url") or image.get("contentUrl") if isinstance(image, dict) else image
            )
            if isinstance(value, str) and value.strip():
                urls.append(urljoin(page.final_url, value.strip()))
    return urls


def analyze_vdp(page: FetchedPage, fingerprints: Sequence[Fingerprint] = ()) -> VdpPhotos:
    soup = BeautifulSoup(page.html, "lxml")
    result = VdpPhotos(url=page.final_url)
    gallery: dict[str, tuple[str, tuple[int, int] | None]] = {}
    other: dict[str, tuple[str, tuple[int, int] | None]] = {}

    for image in soup.find_all("img"):
        source = _source_of(image)
        if source is None or _inside(image, _RELATED):
            continue
        url = urljoin(page.final_url, source)
        if _PLACEHOLDER.search(url):
            result.has_placeholder = True
            continue
        if _NOT_PHOTO.search(urlsplit(url).path) or not url.startswith(("http://", "https://")):
            continue
        width, height = _int(image.get("data-gtm-w")), _int(image.get("data-gtm-h"))
        measured = (width, height) if width and height else None
        shown = width or _int(image.get("width"))
        if shown is not None and shown < MIN_PHOTO_WIDTH:
            # Thumbnails in a gallery still prove a photo exists.
            if not _inside(image, _GALLERY):
                continue
            measured = None
        bucket = gallery if _inside(image, _GALLERY) else other
        key = _photo_key(url)
        if key not in bucket or (measured and bucket[key][1] is None):
            bucket[key] = (url, measured)

    chosen = gallery or other
    structured = {_photo_key(u): u for u in _ld_images(page) if not _PLACEHOLDER.search(u)}
    if len(structured) > len(chosen):
        result.photo_urls = list(structured.values())
    else:
        result.photo_urls = [url for url, _ in chosen.values()]
    result.dimensions = [size for _, size in chosen.values() if size]

    hits = detect_tech(page, fingerprints)
    resources = [str(t.get("src") or t.get("data-src") or "") for t in soup(["iframe", "script"])]
    resources += [response.url for response in page.network]
    labels = " ".join(
        f"{t.get_text(' ', strip=True)} {t.get('aria-label') or ''} {t.get('title') or ''}"
        for t in soup(["button", "a", "iframe"])
    )
    result.has_360 = (
        any(hit.category == "spin_360" for hit in hits)
        or any(_SPIN.search(r) for r in resources)
        or bool(_SPIN_LABEL.search(labels))
    )
    # A site's social video link does not count; only an embedded player does.
    result.has_video = soup.find("video") is not None or any(
        re.search(r"youtube(?:-nocookie)?\.com/embed/|player\.vimeo\.com/video/", r)
        for r in resources
    )
    return result


def sample_photos(pages: Sequence[VdpPhotos], per_page: int = 4, total: int = 12) -> list[str]:
    """A few photo addresses from each sampled page, so a person can look at them."""
    seen: dict[str, None] = {}
    for page in pages:
        for url in page.photo_urls[:per_page]:
            seen.setdefault(url, None)
    return list(seen)[:total]


def aggregate_photo_audit(pages: Sequence[VdpPhotos]) -> PhotoAudit:
    """Summarise sampled VDPs. With no samples every field stays unknown."""
    if not pages:
        return PhotoAudit()
    sizes = [size for page in pages for size in page.dimensions]
    return PhotoAudit(
        avg_photos_per_vdp=round(sum(len(p.photo_urls) for p in pages) / len(pages), 1),
        has_360=any(p.has_360 for p in pages),
        has_video=any(p.has_video for p in pages),
        sample_vdp_urls=[p.url for p in pages],
        sample_photo_urls=sample_photos(pages),
        vdps_sampled=len(pages),
        vdps_with_photos=sum(bool(p.photo_urls) for p in pages),
        median_image_width=int(median(w for w, _ in sizes)) if sizes else None,
        median_image_height=int(median(h for _, h in sizes)) if sizes else None,
    )


_COUNT_KEYS = frozenset(
    {"totalcount", "total_count", "totalvehicles", "total_vehicles", "vehiclecount", "totalresults"}
)
_COUNT_TEXT = re.compile(
    r"(?<![\w$.,])(\d{1,3}(?:,\d{3})+|\d{1,5})\s+(?:"
    r"(?:(?:used|new|certified|pre-owned)\s+)?(?:vehicles|cars)\b"
    r"(?:\s+(?:found|available|in stock|for sale|match))?"
    # "157 records matched your criteria", "42 results found": only with the verb.
    r"|(?:records|results|listings|matches)\s+(?:matched|match|found)\b)",
    re.IGNORECASE,
)


_AFTER_STATE = re.compile(r"\b[A-Z]{2},?\s+$")
#: Larger counts read from page text are taken to be something else (a ZIP code, a total).
MAX_PLAUSIBLE_INVENTORY = 20000


def _count_in_json(value: Any, depth: int = 0) -> tuple[str, int] | None:
    if depth > 4:
        return None
    if isinstance(value, dict):
        for key, child in value.items():
            if str(key).lower() in _COUNT_KEYS and type(child) is int and child >= 0:
                return str(key), child
        children: list[Any] = list(value.values())
    elif isinstance(value, list):
        children = value[:20]
    else:
        return None
    return next((found for c in children if (found := _count_in_json(c, depth + 1))), None)


def estimate_inventory(page: FetchedPage) -> InventoryEstimate | None:
    """Vehicle count from an inventory page, most structured source first."""
    if classify_url(page.final_url) is not PageType.INVENTORY:
        return None
    for node in of_type(json_ld(page.html), "ItemList"):
        count = _int(node.get("numberOfItems"))
        if count is not None and count >= 0:
            return InventoryEstimate(count, "json_ld", f"ItemList.numberOfItems={count}")
    for response in page.network:
        if response.body is None or not re.search(r"inventory|vehicle|search", response.url, re.I):
            continue
        try:
            found = _count_in_json(json.loads(response.body))
        except (json.JSONDecodeError, RecursionError):
            continue
        if found:
            return InventoryEstimate(found[1], "network_json", f"{response.url} {found[0]}")
    text = BeautifulSoup(page.html, "lxml").get_text(" ", strip=True)
    for match in _COUNT_TEXT.finditer(text):
        count = int(match.group(1).replace(",", ""))
        # "Austin, TX 78728 Cars for sale" is a ZIP code, not a count.
        if _AFTER_STATE.search(text[max(0, match.start() - 4) : match.start()]):
            continue
        if count > MAX_PLAUSIBLE_INVENTORY:
            continue
        return InventoryEstimate(count, "page_text", match.group())
    return None
