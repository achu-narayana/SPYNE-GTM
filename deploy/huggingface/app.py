"""Hugging Face Space entry point (free Gradio SDK, which simply runs this file).

It does not use Gradio: it starts the Spyne GTM server (API + built website) on port 7860,
the port the Space exposes. On a fresh disk it first loads the invented demo dealers.
The Space installs our packages from requirements.txt; the code runs from src/.
"""

import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
CLI = "from spyne_gtm.cli import app; app()"


def gtm(*args: str) -> None:
    # Fixed commands; no shell, no outside input.
    subprocess.run(  # noqa: S603
        [sys.executable, "-c", CLI, *args], cwd=HERE, check=True, stdout=subprocess.DEVNULL
    )


def main() -> None:
    if not os.environ.get("GTM_APP_PASSWORD"):
        sys.exit("GTM_APP_PASSWORD is not set: add it under Settings > Variables and secrets.")
    os.environ.setdefault("GTM_LOG_LEVEL", "WARNING")
    os.environ.setdefault("PYTHONUTF8", "1")
    os.environ["PYTHONPATH"] = os.pathsep.join(
        p for p in (str(HERE / "src"), os.environ.get("PYTHONPATH", "")) if p
    )
    names = ("GROQ_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY")
    found = [n for n in names if os.environ.get(n)]  # names only, never values
    print(f"Model keys found: {', '.join(found) or 'none (template writer)'}", file=sys.stderr)
    os.chdir(HERE)
    (HERE / "data").mkdir(exist_ok=True)
    if not (HERE / "data" / "gtm.db").exists():
        print("First start: loading the demo dealers...", file=sys.stderr, flush=True)
        gtm("leads", "load", "data_synthetic/leads.jsonl")
        gtm("leads", "score")
        gtm("groups", "list")
    # Live audits need Chromium. Its own process, so it keeps going after the server starts;
    # if it fails, everything except live audits still works.
    subprocess.Popen(
        [sys.executable, "-m", "playwright", "install", "chromium"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    print("Starting the platform on port 7860", file=sys.stderr, flush=True)
    os.execv(  # noqa: S606
        sys.executable,
        [sys.executable, "-c", CLI, "serve", "--host", "0.0.0.0", "--port", "7860"],  # noqa: S104
    )


if __name__ == "__main__":
    main()
