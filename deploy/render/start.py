"""Render start command: load the dealers on a fresh disk, then serve the API.

Real dealers come from data_public/dealers.jsonl (public business data, made with
scripts/export_public_leads.py); invented ones from data_synthetic/leads.jsonl.

    python deploy/render/start.py

Render sets PORT. The website is hosted on Vercel, which forwards /api/* here, so this
server only needs the API. Live audits are off (GTM_LIVE_AUDIT=off in render.yaml):
the free 512 MB instance cannot run a browser.
"""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def gtm(*args: str) -> None:
    # Fixed commands; no shell, no outside input.
    subprocess.run(  # noqa: S603
        [sys.executable, "-m", "spyne_gtm.cli", *args], cwd=ROOT, check=True
    )


def main() -> None:
    if not os.environ.get("GTM_APP_PASSWORD"):
        sys.exit("GTM_APP_PASSWORD is not set: add it in the Render service's Environment tab.")
    names = ("GROQ_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY")
    found = [n for n in names if os.environ.get(n)]  # names only, never values
    print(f"Model keys found: {', '.join(found) or 'none (template writer)'}", flush=True)
    os.chdir(ROOT)
    (ROOT / "data").mkdir(exist_ok=True)
    if not (ROOT / "data" / "gtm.db").exists():
        print("First start: loading the real and the invented demo dealers...", flush=True)
        gtm("leads", "load", "data_public/dealers.jsonl")
        gtm("leads", "load", "data_synthetic/leads.jsonl")
        gtm("leads", "score")
        gtm("groups", "list")
    port = os.environ.get("PORT", "10000")
    print(f"Starting the API on port {port}", flush=True)
    os.execv(  # noqa: S606
        sys.executable,
        [sys.executable, "-m", "spyne_gtm.cli", "serve", "--host", "0.0.0.0", "--port", port],  # noqa: S104
    )


if __name__ == "__main__":
    main()
