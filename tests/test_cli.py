"""The command line, without browsers or network."""

import json
from collections.abc import Iterator, Sequence
from pathlib import Path

import pytest
import structlog
from typer.testing import CliRunner, Result

from spyne_gtm.cli import app
from spyne_gtm.collectors.agent_reach_client import AgentReachClient, ReachFailure

RECORDED = Path(__file__).parent / "fixtures" / "agent_reach"


@pytest.fixture(autouse=True)
def _no_agent_reach(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Capability calls answer from recordings; any real action fails the test."""

    async def run(_self: AgentReachClient, args: Sequence[str], *, timeout: float) -> str:  # noqa: ASYNC109
        if args[0] in ("channels", "doctor"):
            return (RECORDED / f"{args[0]}.json").read_text(encoding="utf-8")
        if args[:2] == ["github", "search"]:
            return (RECORDED / "github_search.json").read_text(encoding="utf-8")
        raise ReachFailure("UNSUPPORTED", f"unexpected call {args}")

    monkeypatch.setattr(AgentReachClient, "run", run)
    yield
    structlog.reset_defaults()


def gtm(config_dir: Path, *args: str) -> Result:
    return CliRunner().invoke(app, ["--config-dir", str(config_dir), *args])


def test_help_lists_the_commands() -> None:
    result = CliRunner().invoke(app, ["--help"])
    assert result.exit_code == 0
    for name in ("discover", "audit-site", "signals", "jobs", "run", "channels", "export"):
        assert name in result.stdout


def test_channels_prints_json_only(config_dir: Path) -> None:
    result = gtm(config_dir, "channels")
    assert result.exit_code == 0, result.output
    table = {(c["source"], c["action"]): c for c in json.loads(result.stdout)}
    assert not table[("linkedin", "jobs")]["available"]
    allowed = gtm(config_dir, "channels", "--allow-high-risk")
    table = {(c["source"], c["action"]): c for c in json.loads(allowed.stdout)}
    assert table[("linkedin", "jobs")]["available"]


def test_signals_output_is_clean_json_while_logs_go_to_stderr(config_dir: Path) -> None:
    result = gtm(config_dir, "signals", "--source", "github", "--query", "dms")
    assert result.exit_code == 0, result.output
    assert len(json.loads(result.stdout)["documents"]) == 3
    assert '"event": "route_step"' in result.stderr


@pytest.mark.parametrize(
    "args",
    [
        ("jobs", "--source", "linkedin", "--keywords", "photographer"),
        ("signals", "--source", "facebook", "--query", "dealer"),
    ],
)
def test_high_risk_needs_the_flag(config_dir: Path, args: tuple[str, ...]) -> None:
    result = gtm(config_dir, *args)
    assert result.exit_code == 1
    body = json.loads(result.stdout)
    assert body["status"] == "skipped"
    assert "--allow-high-risk" in body["reason"]


@pytest.mark.parametrize(
    "command", [("audit-site", "https://a.example"), ("contacts", "a.example")]
)
def test_websites_need_a_contact_in_the_user_agent(
    config_dir: Path, command: tuple[str, ...]
) -> None:
    result = gtm(config_dir, *command)
    assert result.exit_code == 2
    assert "contact" in result.stderr
    assert result.stdout == ""


def test_run_checks_input_before_starting(config_dir: Path, tmp_path: Path) -> None:
    bad = tmp_path / "bad.csv"
    bad.write_text("url\nlocalhost\n", encoding="utf-8")
    result = gtm(config_dir, "run", "--pipeline", "dealer_site_audit", "--input", str(bad))
    assert result.exit_code == 2
    assert "line 2" in result.stderr
    good = tmp_path / "good.csv"
    good.write_text("url\ndealer.example\n", encoding="utf-8")
    refused = gtm(config_dir, "run", "--pipeline", "dealer_site_audit", "--input", str(good))
    assert refused.exit_code == 2
    assert "contact" in refused.stderr


def test_run_signal_batch_then_export(config_dir: Path, tmp_path: Path) -> None:
    rows = tmp_path / "queries.csv"
    rows.write_text("source,query\ngithub,dms\n", encoding="utf-8")
    args = ("run", "--pipeline", "signal_monitor", "--input", str(rows), "--concurrency", "10")
    first = gtm(config_dir, *args)
    assert first.exit_code == 0, first.output
    assert json.loads(first.stdout)[0]["from_earlier_run"] is False
    assert json.loads(gtm(config_dir, *args).stdout)[0]["from_earlier_run"] is True
    assert json.loads(gtm(config_dir, *args, "--fresh").stdout)[0]["from_earlier_run"] is False

    out = tmp_path / "out"
    for format_ in ("jsonl", "csv"):
        result = gtm(config_dir, "export", "--format", format_, "--out", str(out))
        assert result.exit_code == 0, result.output
        written = json.loads(result.stdout)
        assert written["documents"]["records"] == 3
        assert written["jobs"]["records"] == 1
        assert (out / f"documents.{format_}").exists()


def test_purge_reports_counts(config_dir: Path) -> None:
    result = gtm(config_dir, "purge")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["documents"] == 0


def test_bad_configuration_is_a_usage_error(tmp_path: Path) -> None:
    result = gtm(tmp_path, "channels")
    assert result.exit_code == 2
    assert "missing config file" in result.stderr
