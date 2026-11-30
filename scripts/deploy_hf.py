"""Pushes the platform to a Hugging Face Space (Docker SDK).

    python scripts/deploy_hf.py achu-narayana/spyne-gtm

Needs HF_TOKEN (a write token) in .env. Only files tracked by git are sent, so .env and data/
never leave the machine. The Space gets deploy/huggingface/README.md as its README (it holds
the Space settings). The token is passed to git through the environment, never on the
command line or in output.
"""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run(args: list[str], cwd: Path, env: dict[str, str] | None = None) -> str:
    # Fixed git commands built in this file; no shell, no outside input.
    result = subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, check=False)  # noqa: S603
    if result.returncode != 0:
        sys.exit(f"{args[0]} {args[1]} failed:\n{result.stderr.strip()[-800:]}")
    return result.stdout


def main() -> None:
    if len(sys.argv) != 2 or "/" not in sys.argv[1]:
        sys.exit(__doc__)
    space = sys.argv[1]
    from dotenv import dotenv_values

    token = (dotenv_values(ROOT / ".env").get("HF_TOKEN") or "").strip()
    if not token:
        sys.exit("Set HF_TOKEN (a write token from huggingface.co/settings/tokens) in .env")
    files = run(["git", "ls-files"], ROOT).splitlines()
    if any(f == ".env" or f.startswith("data/") for f in files):
        sys.exit("refusing: .env or data/ is tracked by git")
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        for name in files:
            target = work / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, target)
        shutil.copy2(ROOT / "deploy" / "huggingface" / "README.md", work / "README.md")
        env = {
            **os.environ,
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "http.extraHeader",
            "GIT_CONFIG_VALUE_0": f"Authorization: Bearer {token}",
            "GIT_TERMINAL_PROMPT": "0",
        }
        run(["git", "init", "-q", "-b", "main"], work)
        run(["git", "add", "-A"], work)
        name = run(["git", "config", "--global", "user.name"], ROOT).strip()
        email = run(["git", "config", "--global", "user.email"], ROOT).strip()
        run(
            [
                "git",
                "-c",
                f"user.name={name}",
                "-c",
                f"user.email={email}",
                "commit",
                "-q",
                "-m",
                "Deploy Spyne GTM platform",
            ],
            work,
        )
        url = f"https://huggingface.co/spaces/{space}"
        run(["git", "push", "--force", url, "main"], work, env)
    print(f"Pushed. The Space builds now: {url}  (app: https://{space.replace('/', '-')}.hf.space)")


if __name__ == "__main__":
    main()
