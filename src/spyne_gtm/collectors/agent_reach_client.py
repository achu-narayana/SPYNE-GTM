"""Runs the ``agent-reach`` command line and parses its one-object JSON reply.

Arguments are passed as a list, never through a shell. Only the collector builds
them, from a fixed table of read actions.
"""

import asyncio
import contextlib
import json
import os
import shutil
import signal
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

SCHEMA_VERSION = 1
MAX_OUTPUT_BYTES = 20_000_000
#: Reach enforces ``--timeout`` itself; ours is the backstop.
KILL_GRACE_SECONDS = 15.0
#: Never handed to the child: our secrets, and tokens that would let GitHub reads
#: reach private repositories.
_PRIVATE_ENV = {"ANTHROPIC_API_KEY", "GH_TOKEN", "GITHUB_TOKEN"}
_PRIVATE_PREFIX = "GTM_"


class ReachFailure(Exception):
    """Agent Reach could not be run or did not reply in the expected form."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class _Loose(BaseModel):
    model_config = ConfigDict(extra="ignore")


class ReachItem(_Loose):
    title: str | None = None
    url: str | None = None
    published_at: str | None = None
    text: str | None = None


class ReachError(_Loose):
    code: str
    message: str = ""
    hint: str = ""


class ReachMeta(_Loose):
    attempts: list[dict[str, Any]] = []


class ReachReply(_Loose):
    """The parts of the envelope this project uses. Authors and raw data are dropped."""

    schema_version: int
    ok: bool
    backend: str | None = None
    items: list[ReachItem] = []
    meta: ReachMeta = ReachMeta()
    error: ReachError | None = None


def parse_object(output: str) -> dict[str, Any]:
    """The JSON object in ``output``, checked for the supported schema version."""
    text = output.strip()
    if not text:
        raise ReachFailure("UPSTREAM_BROKEN", "agent-reach printed nothing")
    try:
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            data = json.loads(text.splitlines()[-1])  # a tool logged before the reply
    except (json.JSONDecodeError, RecursionError):
        raise ReachFailure("UPSTREAM_BROKEN", "agent-reach did not print JSON") from None
    if not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION:
        version = data.get("schema_version") if isinstance(data, dict) else None
        raise ReachFailure(
            "UNSUPPORTED", f"unsupported agent-reach reply (schema_version={version!r})"
        )
    return data


def parse_reply(output: str) -> ReachReply:
    try:
        reply = ReachReply.model_validate(parse_object(output))
    except ValidationError as exc:
        raise ReachFailure(
            "UNSUPPORTED", f"agent-reach reply has an unexpected shape: {exc.error_count()} errors"
        ) from None
    if not reply.ok and reply.error is None:
        raise ReachFailure("UNSUPPORTED", "agent-reach reported failure without an error")
    return reply


def child_environment(environ: Mapping[str, str]) -> dict[str, str]:
    kept = {
        name: value
        for name, value in environ.items()
        if name.upper() not in _PRIVATE_ENV and not name.upper().startswith(_PRIVATE_PREFIX)
    }
    return kept | {"PYTHONUTF8": "1"}


class AgentReachClient:
    def __init__(self, command: Sequence[str] = ("agent-reach",)) -> None:
        self._command = list(command)

    def executable(self) -> str:
        found = shutil.which(self._command[0])
        if found is None:
            raise ReachFailure(
                "NEED_SETUP",
                "agent-reach is not installed; follow its docs/install.md on GitHub "
                "(the PyPI package of that name is unrelated)",
            )
        if Path(found).suffix.lower() in {".cmd", ".bat"}:
            # Windows would run it through cmd.exe, which interprets argument text.
            raise ReachFailure("NEED_SETUP", "refusing to run agent-reach through a batch file")
        return found

    async def run(self, args: Sequence[str], *, timeout: float) -> str:  # noqa: ASYNC109
        """Run one command and return its standard output.

        A failed action also exits non-zero with a JSON reply, so the exit code
        is not judged here.
        """
        argv = [self.executable(), *self._command[1:], *args]
        try:
            process = await asyncio.create_subprocess_exec(
                *argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,  # may echo queries; the reply carries the error
                env=child_environment(os.environ),
                cwd=Path.home(),  # tools must not pick up files from this project
                start_new_session=sys.platform != "win32",
            )
        except OSError as exc:
            raise ReachFailure("NEED_SETUP", f"cannot start agent-reach: {exc}") from exc
        try:
            async with asyncio.timeout(timeout + KILL_GRACE_SECONDS):
                output, _ = await process.communicate()
        except TimeoutError:
            raise ReachFailure(
                "TIMEOUT", f"agent-reach did not finish within {timeout:.0f} s"
            ) from None
        finally:
            if process.returncode is None:
                await _kill_tree(process)
        if len(output) > MAX_OUTPUT_BYTES:
            raise ReachFailure("UPSTREAM_BROKEN", "agent-reach reply is too large")
        return output.decode("utf-8", errors="replace")


async def _kill_tree(process: asyncio.subprocess.Process) -> None:
    """Stop the command and the tools it started."""
    try:
        if sys.platform == "win32":
            taskkill = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32/taskkill.exe"
            killer = await asyncio.create_subprocess_exec(
                str(taskkill),
                "/PID",
                str(process.pid),
                "/T",
                "/F",
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            await killer.wait()
        else:
            os.killpg(process.pid, signal.SIGKILL)
    except (OSError, ProcessLookupError):
        pass
    with contextlib.suppress(ProcessLookupError):
        process.kill()
    try:
        async with asyncio.timeout(5):
            await process.communicate()
    except TimeoutError:
        pass  # a stray grandchild still holds the pipe
