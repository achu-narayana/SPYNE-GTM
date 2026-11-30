"""Hugging Face Space entry point (free Gradio SDK, which simply runs this file).

It does not use Gradio: it starts the Spyne GTM server (API + built website) on port 7860,
the port the Space exposes. On a fresh disk it first loads the invented demo dealers.
"""

import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent


def gtm(*args: str) -> None:
    exe = shutil.which("gtm") or "gtm"
    # Fixed commands; no shell, no outside input.
    subprocess.run([exe, *args], cwd=HERE, check=True, stdout=subprocess.DEVNULL)  # noqa: S603


def install_browser() -> None:
    """Live audits need Chromium. Best effort: the rest of the platform works without it."""
    result = subprocess.run(
        [sys.executable, "-m", "playwright", "install", "chromium"],
        cwd=HERE,
        capture_output=True,
        text=True,
        check=False,
    )
    state = "ready" if result.returncode == 0 else "not available (live audits disabled)"
    print(f"Chromium for live audits: {state}", file=sys.stderr, flush=True)


def main() -> None:
    if not os.environ.get("GTM_APP_PASSWORD"):
        sys.exit("GTM_APP_PASSWORD is not set: add it under Settings > Variables and secrets.")
    os.environ.setdefault("GTM_LOG_LEVEL", "WARNING")
    os.environ.setdefault("PYTHONUTF8", "1")
    names = ("GROQ_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY")
    found = [n for n in names if os.environ.get(n)]  # names only, never values
    print(f"Model keys found: {', '.join(found) or 'none (template writer)'}", file=sys.stderr)
    (HERE / "data").mkdir(exist_ok=True)
    if not (HERE / "data" / "gtm.db").exists():
        print("First start: loading the demo dealers...", file=sys.stderr, flush=True)
        gtm("leads", "load", "data_synthetic/leads.jsonl")
        gtm("leads", "score")
        gtm("groups", "list")
    threading.Thread(target=install_browser, daemon=True).start()
    exe = shutil.which("gtm") or "gtm"
    os.chdir(HERE)
    os.execv(exe, [exe, "serve", "--host", "0.0.0.0", "--port", "7860"])  # noqa: S104, S606


if __name__ == "__main__":
    main()
