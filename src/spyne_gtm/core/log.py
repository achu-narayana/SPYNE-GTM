"""Structured logging with a per-job trace ID and redaction of secrets and emails."""

import logging
import re
import sys
from collections.abc import Iterator, Mapping, MutableMapping
from contextlib import contextmanager
from typing import Any, TextIO
from uuid import uuid4

import structlog

REDACTED = "[REDACTED]"
_SENSITIVE_KEY = re.compile(
    r"(?:^|[_-])(?:password|passwd|secret|token|api[_-]?key|apikey|authorization|cookies?"
    r"|credentials?|proxy[_-]url|database[_-]url)(?:$|[_-])",
    re.IGNORECASE,
)
_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # credentials embedded in a URL
    (re.compile(r"([a-z][a-z0-9+.-]*://)[^/\s'\"]*@", re.IGNORECASE), rf"\1{REDACTED}@"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{8,}"), REDACTED),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{16,}"), REDACTED),
    # Groq, Hugging Face, Pinecone, Langfuse public, Google and CRM keys
    (re.compile(r"\b(?:gsk_|hf_|pcsk_|pk-lf-)[A-Za-z0-9_-]{16,}"), REDACTED),
    (re.compile(r"\bAIza[A-Za-z0-9_-]{20,}"), REDACTED),
    (re.compile(r"\bAQ\.[A-Za-z0-9_.-]{20,}"), REDACTED),
    (re.compile(r"\bcrm_[A-Za-z0-9]{24,}"), REDACTED),
    (re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE), f"Bearer {REDACTED}"),
    (
        re.compile(
            r"([?&](?:access_token|token|api_key|apikey|key|password|signature|sig)=)[^&\s'\"]+",
            re.IGNORECASE,
        ),
        rf"\1{REDACTED}",
    ),
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "[email]"),
)


def redact(value: Any) -> Any:
    """Recursively remove secrets and email addresses from a log value."""
    if isinstance(value, str):
        for pattern, replacement in _PATTERNS:
            value = pattern.sub(replacement, value)
        return value
    if isinstance(value, Mapping):
        return {
            k: REDACTED if _SENSITIVE_KEY.search(str(k)) else redact(v) for k, v in value.items()
        }
    if isinstance(value, list | tuple | set | frozenset):
        return [redact(item) for item in value]
    if value is None or isinstance(value, bool | int | float):
        return value
    # Exceptions, URLs and other objects are rendered first, then cleaned.
    return redact(str(value))


def _redact_processor(
    _logger: Any, _method: str, event: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    cleaned: dict[str, Any] = redact(event)
    return cleaned


def configure_logging(
    level: str = "INFO", *, json_output: bool = True, stream: TextIO | None = None
) -> None:
    """Configure structlog. Logs go to stderr so that CLI output stays clean."""
    renderer: Any = (
        structlog.processors.JSONRenderer()
        if json_output
        else structlog.dev.ConsoleRenderer(colors=False)
    )
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            # Tracebacks become text before redaction so they are cleaned too.
            structlog.processors.format_exc_info,
            _redact_processor,
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.getLevelName(level.upper())),
        logger_factory=structlog.PrintLoggerFactory(file=stream or sys.stderr),
        cache_logger_on_first_use=False,
    )


def get_logger(name: str) -> Any:
    """A logger that picks up the configuration in force when it is used.

    Calling ``bind`` here would freeze the defaults, which print to standard output
    without redaction, for every module imported before :func:`configure_logging`.
    """
    return structlog.get_logger(component=name)


@contextmanager
def job_context(job_id: str, **fields: Any) -> Iterator[str]:
    """Attach a trace ID to every log line emitted inside this block (and its tasks)."""
    trace_id = uuid4().hex[:16]
    with structlog.contextvars.bound_contextvars(trace_id=trace_id, job_id=job_id, **fields):
        yield trace_id
