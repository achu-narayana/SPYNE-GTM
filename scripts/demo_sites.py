"""Three invented dealer websites, served from this machine for the demo.

Every name, address and number is made up. The pages load nothing from the internet:
the demo's browser resolves every host name to this machine.
"""

import json
import struct
import threading
import zlib
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


@dataclass(frozen=True)
class DemoDealer:
    host: str
    name: str
    city: str
    inventory: int
    photos: int
    width: int
    spin: bool = False
    video: bool = False
    scripts: tuple[str, ...] = ()


DEALERS = (
    DemoDealer(
        "northside-motors.test",
        "Northside Motors (demo)",
        "Springfield",
        inventory=214,
        photos=24,
        width=1280,
        spin=True,
        video=True,
        scripts=("https://static.dealer.com/app.js", "https://cdn.spincar.com/player.js"),
    ),
    DemoDealer(
        "harbor-used-cars.test",
        "Harbor Used Cars (demo)",
        "Port Ellis",
        inventory=57,
        photos=8,
        width=800,
        scripts=("/wp-content/themes/dealer/site.js",),
    ),
    DemoDealer(
        "valley-auto.test",
        "Valley Auto Sales (demo)",
        "Millbrook",
        inventory=19,
        photos=2,
        width=400,
        scripts=("https://cdn.dealeron.com/site.js",),
    ),
)


@lru_cache
def _png(width: int, height: int) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = struct.pack(">I", zlib.crc32(kind + data))
        return struct.pack(">I", len(data)) + kind + data + crc

    rows = (b"\0" + b"\x80" * width * 3) * height
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )


def _page(dealer: DemoDealer, title: str, body: str, head: str = "") -> str:
    scripts = "".join(f'<script src="{src}" async></script>' for src in dealer.scripts)
    menu = (
        '<nav><a href="/">Home</a> <a href="/inventory">Used inventory</a> '
        '<a href="/about-us">About us</a> <a href="/meet-our-staff">Meet our staff</a> '
        '<a href="/careers">Careers</a></nav>'
    )
    return (
        f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
        f"<title>{title} | {dealer.name}</title>{head}{scripts}</head><body>"
        f"<header>{menu}</header><main><h1>{title}</h1>{body}</main>"
        f"<footer>{dealer.name}, {dealer.city}</footer></body></html>"
    )


def _html(dealer: DemoDealer, path: str) -> str | None:
    about = (
        f"<p>{dealer.name} is an invented dealership in {dealer.city}, used to show what "
        "an audit reads from a website. None of its details are real.</p>"
    )
    if path == "/":
        data = {
            "@context": "https://schema.org",
            "@type": "AutoDealer",
            "name": dealer.name,
            "telephone": "+1 555 0100",
            "email": f"sales@{dealer.host}",
            "address": {
                "@type": "PostalAddress",
                "streetAddress": "1 Example Road",
                "addressLocality": dealer.city,
            },
        }
        head = f'<script type="application/ld+json">{json.dumps(data)}</script>'
        return _page(dealer, "Welcome", about, head)
    if path == "/inventory":
        cars = "".join(
            f'<li><a href="/used/2021-honda-civic-{n}">2021 Honda Civic, stock {n}</a></li>'
            for n in range(3)
        )
        return _page(
            dealer, "Used inventory", f"<p>{dealer.inventory} vehicles in stock</p><ul>{cars}</ul>"
        )
    if path.startswith("/used/"):
        number = path.rsplit("-", 1)[-1]
        photos = "".join(
            f'<img src="/photos/{number}-{n}.png" width="{dealer.width}" alt="photo {n}">'
            for n in range(dealer.photos)
        )
        extras = "<button>360° view</button>" if dealer.spin else ""
        if dealer.video:
            extras += '<video controls src="/walkaround.mp4"></video>'
        return _page(
            dealer, "2021 Honda Civic", f'<div class="gallery">{photos}</div>{extras}{about}'
        )
    if path == "/about-us":
        return _page(dealer, "About us", about)
    if path == "/meet-our-staff":
        people = [("Alex Example", "General Manager"), ("Sam Sample", "Inventory Manager")]
        listed = [
            {"@context": "https://schema.org", "@type": "Person", "name": n, "jobTitle": t}
            for n, t in people
        ]
        head = f'<script type="application/ld+json">{json.dumps(listed)}</script>'
        rows = "".join(f"<li>{n}, {t}</li>" for n, t in people)
        return _page(dealer, "Meet our staff", f"<ul>{rows}</ul>{about}", head)
    if path == "/careers":
        return _page(
            dealer,
            "Careers",
            "<p>We are hiring a vehicle photographer. Apply in person.</p>" + about,
        )
    return None


@contextmanager
def serve_dealers() -> Iterator[int]:
    """Serve all demo sites on one port, chosen by host name. Yields the port."""
    by_host = {dealer.host: dealer for dealer in DEALERS}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args: Any) -> None:
            pass

        def do_GET(self) -> None:
            dealer = by_host.get(self.headers.get("Host", "").partition(":")[0])
            path = self.path.partition("?")[0]
            status, kind, body = 404, "text/html", b"not found"
            if dealer and path.startswith("/photos/"):
                status, kind = 200, "image/png"
                body = _png(dealer.width, dealer.width * 3 // 4)
            elif dealer and path == "/robots.txt":
                status, kind, body = 200, "text/plain", b"User-agent: *\nAllow: /\n"
            elif dealer and (page := _html(dealer, path)):
                status, body = 200, page.encode()
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server.server_port
    finally:
        server.shutdown()
        server.server_close()
