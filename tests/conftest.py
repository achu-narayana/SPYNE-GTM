import shutil
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from browser import make_fast
from spyne_gtm.core.compliance import ComplianceGuard
from spyne_gtm.core.config import AppConfig, load_config
from spyne_gtm.core.log import configure_logging
from spyne_gtm.core.storage import Database, Storage

PROJECT_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _fresh_logging() -> None:
    """Command tests point logging at a stream that closes; later tests need a live one."""
    configure_logging()


@pytest.fixture(autouse=True)
def _clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests must not depend on the developer's environment variables."""
    for name in (
        "ANTHROPIC_API_KEY",
        "GTM_PROXY_URL",
        "GTM_DATABASE_URL",
        "GTM_USER_AGENT",
        "GTM_LLM_PROVIDER",
        "GTM_LOG_LEVEL",
        "GTM_CONFIG_DIR",
        "GROQ_API_KEY",
        "OPENROUTER_API_KEY",
        "GEMINI_API_KEY",
        "HF_TOKEN",
        "EXA_API_KEY",
        "PINECONE_API_KEY",
        "LANGFUSE_PUBLIC_KEY",
        "LANGFUSE_SECRET_KEY",
        "LANGFUSE_HOST",
        "CRM_API_KEY",
        "CRM_BASE_URL",
        "GTM_VLLM_BASE_URL",
        "GTM_OUTBOX_DIR",
        "GTM_KILL_FILE",
        "GTM_ALERT_WEBHOOK_URL",
        "GTM_DEMO_WEB",
        "GTM_DELIVERY_MODE",
        "GTM_SMTP_HOST",
        "GTM_SMTP_PORT",
        "GTM_SMTP_USER",
        "GTM_SMTP_PASSWORD",
        "GTM_IMAP_HOST",
        "GTM_TEST_INBOX",
        "GTM_APP_PASSWORD",
        "GTM_SESSION_SECRET",
        "GTM_LIVE_AUDIT",
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def config_dir(tmp_path: Path) -> Path:
    """A private copy of the shipped config, without any local .env."""
    target = tmp_path / "config"
    shutil.copytree(PROJECT_ROOT / "config", target)
    return target


@pytest.fixture
def config(config_dir: Path) -> AppConfig:
    return load_config(config_dir)


@pytest.fixture
def fast_config(config: AppConfig) -> AppConfig:
    return make_fast(config)


@pytest.fixture
def guard(config: AppConfig) -> ComplianceGuard:
    return ComplianceGuard(config.settings.compliance, config.sources)


@pytest.fixture
async def database(config: AppConfig) -> AsyncIterator[Database]:
    async with Database(config.settings.database_url) as db:
        yield db


@pytest.fixture
def storage(database: Database, guard: ComplianceGuard) -> Storage:
    return Storage(database, guard)
