import asyncio
import io
import json
from collections.abc import Iterator
from typing import Any

import pytest
import structlog

from spyne_gtm.core.log import configure_logging, get_logger, job_context

#: Created at import time, before any configuration, like every module's logger.
EARLY = get_logger("early")


@pytest.fixture
def output() -> Iterator[io.StringIO]:
    stream = io.StringIO()
    configure_logging("INFO", stream=stream)
    yield stream
    structlog.reset_defaults()


def _lines(stream: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(line) for line in stream.getvalue().splitlines()]


def test_secrets_and_emails_are_redacted(output: io.StringIO) -> None:
    get_logger("t").info(
        "request to https://user:pw123@proxy.example.com/?api_key=abc123&q=cars",
        api_key="plain-secret",
        headers={"Authorization": "Bearer abcdefghijk", "Set-Cookie": "sid=zzz"},
        note="key sk-ant-api03-abcdefgh and jane@dealer.com",
        input_tokens=42,
    )
    text = output.getvalue()
    for secret in ("pw123", "abc123", "plain-secret", "abcdefghijk", "sid=zzz", "sk-ant", "jane@"):
        assert secret not in text
    (line,) = _lines(output)
    assert line["input_tokens"] == 42
    assert "q=cars" in line["event"]


def test_exception_text_is_redacted(output: io.StringIO) -> None:
    try:
        raise ValueError("failed for postgresql://admin:topsecret@db/gtm")
    except ValueError:
        get_logger("t").exception("boom")
    assert "topsecret" not in output.getvalue()
    assert "ValueError" in output.getvalue()


def test_level_filter(output: io.StringIO) -> None:
    get_logger("t").debug("hidden")
    assert output.getvalue() == ""


async def test_trace_ids_are_isolated_per_job(output: io.StringIO) -> None:
    log = get_logger("t")

    async def run(job_id: str) -> str:
        with job_context(job_id) as trace_id:
            await asyncio.sleep(0)
            log.info("working", expected=job_id)
        return trace_id

    traces = await asyncio.gather(run("a"), run("b"))
    log.info("outside")
    *inside, outside = _lines(output)
    assert traces[0] != traces[1]
    for line in inside:
        assert line["job_id"] == line["expected"]
        assert line["trace_id"] == traces[line["job_id"] == "b"]
    assert "trace_id" not in outside


def test_loggers_created_before_configuration_follow_it(
    output: io.StringIO, capsys: pytest.CaptureFixture[str]
) -> None:
    EARLY.info("early event", api_key="plain-secret")
    (line,) = _lines(output)
    assert line["component"] == "early"
    assert line["api_key"] != "plain-secret"
    assert capsys.readouterr().out == ""
