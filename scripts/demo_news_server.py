"""Local web server with news pages and RSS feeds for the invented dealers.

Each ``.test`` dealer from data_synthetic/leads.jsonl gets a home page and either an RSS feed
or an HTML news page. One dealer disallows /news in robots.txt, so the watcher must skip it.
Posts live in a JSON file, so "publishing" a post is visible immediately.

    python scripts/demo_news_server.py serve --port 8765 --state data/demo_news.json
    python scripts/demo_news_server.py publish sunrise-motors.test "Now hiring a photographer"

Then set GTM_DEMO_WEB=http://127.0.0.1:8765 for the watcher.
"""

import argparse
import html
import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LEADS = ROOT / "data_synthetic" / "leads.jsonl"
ROBOTS_BLOCKED = "golden-mile-motors.test"
START = datetime(2026, 11, 1, 9, 0, tzinfo=UTC)
INITIAL = [
    ("Holiday service specials", "Oil change and tire rotation offers through December."),
    ("Meet our new service manager", "Say hello next time you visit the service lane."),
]


def dealers() -> list[tuple[str, str]]:
    rows = [json.loads(line) for line in LEADS.read_text(encoding="utf-8").splitlines() if line]
    return [(r["company"]["domain"], r["company"]["name"]) for r in rows]


def slugify(text: str) -> str:
    return "-".join("".join(c.lower() if c.isalnum() else " " for c in text).split())[:60]


def initial_state() -> dict[str, list[dict[str, str]]]:
    state = {}
    for index, (domain, _name) in enumerate(dealers()):
        posts = []
        for n, (title, summary) in enumerate(INITIAL):
            when = START + timedelta(days=index % 7 + n * 5)
            posts.append(
                {
                    "slug": slugify(title),
                    "title": title,
                    "summary": summary,
                    "date": when.isoformat(),
                }
            )
        state[domain] = posts
    return state


def load_state(path: Path) -> dict[str, list[dict[str, str]]]:
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(initial_state(), indent=1), encoding="utf-8")
    data: dict[str, list[dict[str, str]]] = json.loads(path.read_text(encoding="utf-8"))
    return data


def publish(path: Path, domain: str, title: str, summary: str = "") -> dict[str, str]:
    state = load_state(path)
    if domain not in state:
        raise SystemExit(f"unknown dealer {domain}")
    post = {
        "slug": slugify(title),
        "title": title,
        "summary": summary,
        "date": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    state[domain].insert(0, post)
    path.write_text(json.dumps(state, indent=1), encoding="utf-8")
    return post


def uses_feed(domain: str) -> bool:
    return sorted(d for d, _ in dealers()).index(domain) % 2 == 0


def make_handler(state_path: Path) -> type[BaseHTTPRequestHandler]:
    names = dict(dealers())

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args: object) -> None:
            return

        def _send(self, status: int, body: str, kind: str = "text/html; charset=utf-8") -> None:
            data = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            host = (self.headers.get("Host") or "").split(":")[0].lower()
            if host not in names:
                self._send(404, "unknown site")
                return
            name = html.escape(names[host])
            posts = load_state(state_path)[host]
            path = self.path.split("?")[0]
            if path == "/robots.txt":
                blocked = "Disallow: /news\n" if host == ROBOTS_BLOCKED else ""
                self._send(200, f"User-agent: *\n{blocked}", "text/plain")
            elif path == "/":
                feed = (
                    '<link rel="alternate" type="application/rss+xml" href="/feed.xml">'
                    if uses_feed(host)
                    else ""
                )
                self._send(
                    200,
                    f"<html><head><title>{name}</title>{feed}</head><body>"
                    f"<nav><a href='/inventory'>Inventory</a> <a href='/news'>News</a>"
                    f"</nav><h1>{name}</h1></body></html>",
                )
            elif path == "/feed.xml" and uses_feed(host):
                items = "".join(
                    f"<item><title>{html.escape(p['title'])}</title>"
                    f"<link>https://{host}/news/{p['slug']}</link>"
                    f"<description>{html.escape(p['summary'])}</description>"
                    f"<pubDate>{format_datetime(datetime.fromisoformat(p['date']))}</pubDate></item>"
                    for p in posts
                )
                self._send(
                    200,
                    f'<?xml version="1.0"?><rss version="2.0"><channel>'
                    f"<title>{name}</title>{items}</channel></rss>",
                    "application/rss+xml",
                )
            elif path == "/news":
                articles = "".join(
                    f"<article><h2><a href='/news/{p['slug']}'>{html.escape(p['title'])}</a></h2>"
                    f"<time datetime='{p['date']}'></time>"
                    f"<p>{html.escape(p['summary'])}</p></article>"
                    for p in posts
                )
                self._send(200, f"<html><body><h1>News from {name}</h1>{articles}</body></html>")
            else:
                self._send(404, "not found")

    return Handler


@contextmanager
def serve_news(state_path: Path, port: int = 0) -> Iterator[str]:
    """Run the server in a background thread; yields its base URL."""
    load_state(state_path)
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(state_path))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--state", type=Path, default=ROOT / "data" / "demo_news.json")
    pub = sub.add_parser("publish")
    pub.add_argument("domain")
    pub.add_argument("title")
    pub.add_argument("summary", nargs="?", default="")
    pub.add_argument("--state", type=Path, default=ROOT / "data" / "demo_news.json")
    args = parser.parse_args()
    if args.command == "publish":
        print(json.dumps(publish(args.state, args.domain, args.title, args.summary)))
        return
    with serve_news(args.state, args.port) as url:
        print(f"Serving invented dealer news at {url} (Ctrl+C to stop)")
        threading.Event().wait()


if __name__ == "__main__":
    main()
