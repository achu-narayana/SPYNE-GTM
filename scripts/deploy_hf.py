"""Pushes the platform to a free Hugging Face Space (Gradio SDK, running our own server).

    python scripts/deploy_hf.py arch-nar/spyne-gtm
    python scripts/deploy_hf.py --dry-run <empty folder>   (stage only, no push)

Needs HF_TOKEN (a write token) in .env. Only files tracked by git are sent, so .env and data/
never leave the machine. The Space gets deploy/huggingface/README.md as its README (it holds
the Space settings). Files are uploaded with huggingface_hub; the token is never printed.
"""

import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run(args: list[str], cwd: Path, env: dict[str, str] | None = None) -> str:
    # Fixed git commands built in this file; no shell, no outside input.
    try:
        result = subprocess.run(  # noqa: S603
            args, cwd=cwd, env=env, capture_output=True, text=True, check=False, timeout=600
        )
    except subprocess.TimeoutExpired:
        sys.exit(f"{args[0]} {args[1]} took over 10 minutes; stopped")
    if result.returncode != 0:
        sys.exit(f"{args[0]} {args[1]} failed:\n{result.stderr.strip()[-800:]}")
    return result.stdout


def stage(work: Path) -> None:
    """Copies what the Space needs into `work`: tracked files plus the built website."""
    files = run(["git", "ls-files"], ROOT).splitlines()
    if any(f == ".env" or f.startswith("data/") for f in files):
        sys.exit("refusing: .env or data/ is tracked by git")
    for name in files:
        target = work / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / name, target)
    # Free Gradio Space: app.py starts our server; the website is built here and sent
    # with the files, because the Space only installs Python packages.
    for extra in ("README.md", "app.py", "packages.txt"):
        shutil.copy2(ROOT / "deploy" / "huggingface" / extra, work / extra)
    # The Space installs requirements.txt before our code is copied in, so "." cannot be
    # installed: list the real dependencies from pyproject.toml instead.
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    extras = project["optional-dependencies"]
    deps = [*project["dependencies"], *extras["agents"], *extras["api"]]
    (work / "requirements.txt").write_text("\n".join(deps) + "\n", encoding="utf-8")
    (work / "Dockerfile").unlink(missing_ok=True)
    npm = shutil.which("npm")
    if npm is None:
        sys.exit("npm is needed to build the website (install Node.js)")
    run([npm, "run", "build"], ROOT / "frontend")
    shutil.copytree(ROOT / "frontend" / "dist", work / "frontend" / "dist")


def main() -> None:
    if len(sys.argv) == 3 and sys.argv[1] == "--dry-run":
        work = Path(sys.argv[2]).resolve()
        work.mkdir(parents=True, exist_ok=False)
        stage(work)
        print(f"Staged the Space files in {work} (nothing pushed)")
        return
    if len(sys.argv) != 2 or "/" not in sys.argv[1]:
        sys.exit(__doc__)
    space = sys.argv[1]
    from dotenv import dotenv_values

    token = (dotenv_values(ROOT / ".env").get("HF_TOKEN") or "").strip()
    if not token:
        sys.exit("Set HF_TOKEN (a write token from huggingface.co/settings/tokens) in .env")
    from huggingface_hub import HfApi

    api = HfApi(token=token)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        stage(work)
        # Replaces the Space's files with the staged ones (old files are removed).
        api.upload_folder(
            folder_path=work,
            repo_id=space,
            repo_type="space",
            commit_message="Deploy Spyne GTM platform",
            delete_patterns="*",
        )
    url = f"https://huggingface.co/spaces/{space}"
    print(f"Pushed. The Space builds now: {url}  (app: https://{space.replace('/', '-')}.hf.space)")


if __name__ == "__main__":
    main()
