"""Langfuse tracing for model calls and graph steps, off unless keys are configured.

Prompts hold synthetic demo data only. Langfuse's own masking hook removes email
addresses and the known key formats before anything leaves the machine.
"""

import os
from typing import Any

from langchain_core.runnables import RunnableConfig

from spyne_gtm.core.config import AppConfig
from spyne_gtm.core.log import get_logger, redact

log = get_logger(__name__)


class Tracer:
    """No-op tracer."""

    enabled = False

    def run_config(self) -> RunnableConfig:
        return {}

    def score(self, name: str, value: float, comment: str = "") -> None:
        return None

    def flush(self) -> None:
        return None


class LangfuseTracer(Tracer):
    enabled = True

    def __init__(self, client: Any, handler: Any) -> None:
        self._client = client
        self._handler = handler

    def run_config(self) -> RunnableConfig:
        return {"callbacks": [self._handler], "metadata": {"app": "spyne-gtm-demo"}}

    def score(self, name: str, value: float, comment: str = "") -> None:
        try:
            self._client.create_score(name=name, value=value, comment=comment[:500])
        except Exception as exc:  # tracing must never break a run
            log.warning("tracing.score_failed", error=type(exc).__name__)

    def flush(self) -> None:
        try:
            self._client.flush()
        except Exception as exc:
            log.warning("tracing.flush_failed", error=type(exc).__name__)


def _mask(*, data: Any, **_: Any) -> Any:
    return redact(data)


def make_tracer(config: AppConfig) -> Tracer:
    secrets = config.secrets
    if not (secrets.langfuse_public_key and secrets.langfuse_secret_key):
        return Tracer()
    try:
        from langfuse import Langfuse
        from langfuse.langchain import CallbackHandler

        client = Langfuse(
            public_key=secrets.langfuse_public_key.get_secret_value(),
            secret_key=secrets.langfuse_secret_key.get_secret_value(),
            host=secrets.langfuse_host or "https://cloud.langfuse.com",
            mask=_mask,
            environment=os.environ.get("GTM_ENVIRONMENT", "demo"),
        )
        handler = CallbackHandler(public_key=secrets.langfuse_public_key.get_secret_value())
    except Exception as exc:
        log.warning("tracing.disabled", error=type(exc).__name__)
        return Tracer()
    return LangfuseTracer(client, handler)
