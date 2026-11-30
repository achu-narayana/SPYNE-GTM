"""A local synthetic dealer website, reached in the browser as ``dealer.test``."""

import struct
import threading
import zlib
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from spyne_gtm.core.models import CollectOutcome, FetchedPage

FIXTURES = Path(__file__).parent / "fixtures" / "dealer_site"
ROBOTS = "User-agent: *\nDisallow: /private/\n"
_ROUTES = {
    "/": "index.html",
    "/inventory": "inventory.html",
    "/meet-our-staff": "staff.html",
}
_TEXT = "<p>" + "A synthetic page about a car dealership used in tests. " * 8 + "</p>"
# Content that appears only after a real wheel event, which a script scroll never sends.
_WHEEL = (
    "<html><body>" + _TEXT + '<div style="height:3000px"></div><script>'
    "addEventListener('wheel', () => { if (!document.getElementById('late')) {"
    "fetch('/api/inventory').then(r => r.json()).then(() => {"
    "const d = document.createElement('div'); d.id = 'late'; d.textContent = 'late content';"
    "document.body.appendChild(d); }); } }, { once: true });"
    "</script><a href='/about-us'>About us</a></body></html>"
)
# Writes what page scripts can see of the browser into the document.
_FINGERPRINT = (
    "<html><body>" + _TEXT + "<script>"
    "for (const [id, value] of [['agent', navigator.userAgent], "
    "['driver', String(navigator.webdriver)]]) { const d = document.createElement('div');"
    "d.id = id; d.textContent = value; document.body.appendChild(d); }"
    "</script></body></html>"
)


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def fixture_page(name: str, url: str, **overrides: Any) -> FetchedPage:
    data: dict[str, Any] = {
        "url": url,
        "final_url": url,
        "outcome": CollectOutcome.OK,
        "status_code": 200,
        "html": fixture(name),
        "collector": "test",
    }
    return FetchedPage(**(data | overrides))


@lru_cache
def png(width: int, height: int) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        )

    rows = (b"\0" + b"\x80" * width * 3) * height
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )


@dataclass
class Site:
    port: int = 0
    hits: list[str] = field(default_factory=list)
    agents: set[str] = field(default_factory=set)
    failures_left: int = 2  # how often /flaky answers 503 before it recovers

    @property
    def base(self) -> str:
        return f"http://dealer.test:{self.port}"

    def paths(self) -> list[str]:
        return [hit.partition("?")[0] for hit in self.hits]


@contextmanager
def serve_site() -> Iterator[Site]:
    site = Site()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args: object) -> None:
            pass

        def _send(
            self,
            status: int,
            body: bytes,
            kind: str = "text/html",
            location: str = "",
            retry_after: str = "",
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            if location:
                self.send_header("Location", location)
            if retry_after:
                self.send_header("Retry-After", retry_after)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            site.hits.append(self.path)
            site.agents.add(self.headers.get("User-Agent", ""))
            path = self.path.partition("?")[0]
            if path == "/drop":
                self.close_connection = True  # no response at all
            elif path in _ROUTES:
                self._send(200, fixture(_ROUTES[path]).encode())
            elif path.startswith("/used/"):
                name = "vdp_empty.html" if path.endswith("-1") else "vdp_full.html"
                self._send(200, fixture(name).replace("__PORT__", str(site.port)).encode())
            elif path == "/robots.txt":
                self._send(200, ROBOTS.encode(), "text/plain")
            elif path == "/api/inventory":
                self._send(200, b'{"results": {"totalCount": 48}}', "application/json")
            elif path.startswith("/photos/"):
                self._send(200, png(800, 600), "image/png")
            elif path.startswith("/img/") or path == "/secret.png":
                self._send(200, png(120, 40), "image/png")
            elif path == "/small":
                self._send(200, b"<html><body><h1>Hi</h1><div id=x></div></body></html>")
            elif path == "/fingerprint":
                self._send(200, _FINGERPRINT.encode())
            elif path == "/wheel":
                self._send(200, _WHEEL.encode())
            elif path == "/flaky" and site.failures_left > 0:
                site.failures_left -= 1
                self._send(503, b"<html><body>busy</body></html>")
            elif path == "/come-back-later":
                self._send(429, b"<html><body>later</body></html>", retry_after="3600")
            elif path.startswith("/limited"):
                self._send(429, b"<html><body>slow down</body></html>")
            elif path.startswith("/forbidden"):
                self._send(403, b"<html><body>forbidden</body></html>")
            elif path == "/to-private":
                self._send(302, b"", location="/private/admin")
            elif path == "/missing":
                self._send(404, b"<html><body>not found</body></html>")
            else:
                self._send(200, f"<html><body><h1>{path}</h1>{_TEXT}</body></html>".encode())

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    site.port = server.server_port
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield site
    finally:
        server.shutdown()
        server.server_close()
