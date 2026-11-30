from pathlib import Path

import pytest

from spyne_gtm.core.config import AppConfig, ConfigError, load_config
from spyne_gtm.core.models import SourceType


def _replace(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def test_shipped_config_loads(config: AppConfig) -> None:
    assert config.settings.llm.provider == "anthropic/claude-opus-5-5"
    assert config.settings.proxy.enabled is False
    assert config.settings.stealth.domains == []
    assert config.settings.agent_reach.burner_channels == []
    assert all(rule.respect_robots for rule in config.sources.sources.values())
    assert not config.has_contact_in_user_agent


def test_sqlite_path_resolves_to_project_root(config: AppConfig) -> None:
    assert config.settings.database_url.endswith(f"{config.root.as_posix()}/data/gtm.db")


def test_environment_overrides(config_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GTM_USER_AGENT", "Bot/1 (+https://example.org)")
    monkeypatch.setenv("GTM_LLM_PROVIDER", "anthropic/claude-haiku-5-5")
    monkeypatch.setenv("GTM_LOG_LEVEL", "debug")
    config = load_config(config_dir)
    assert config.has_contact_in_user_agent
    assert config.settings.llm.provider == "anthropic/claude-haiku-5-5"
    assert config.settings.logging.level == "DEBUG"


def test_dotenv_is_read_and_masked(config_dir: Path) -> None:
    (config_dir.parent / ".env").write_text(
        "ANTHROPIC_API_KEY=sk-test-value\nGTM_PROXY_URL=\n", encoding="utf-8"
    )
    config = load_config(config_dir)
    assert config.secrets.anthropic_api_key is not None
    assert config.secrets.anthropic_api_key.get_secret_value() == "sk-test-value"
    assert config.secrets.proxy_url is None
    assert "sk-test-value" not in repr(config)


def test_bad_override_does_not_echo_values(
    config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GTM_LOG_LEVEL", "hunter2")
    with pytest.raises(ConfigError, match=r"logging\.level") as error:
        load_config(config_dir)
    assert "hunter2" not in str(error.value).lower()


def test_unknown_key_rejected(config_dir: Path) -> None:
    _replace(config_dir / "settings.yaml", "concurrency:", "concurency:")
    with pytest.raises(ConfigError, match="concurency"):
        load_config(config_dir)


def test_high_risk_cannot_be_downgraded(config_dir: Path) -> None:
    _replace(
        config_dir / "sources.yaml",
        "linkedin:  { enabled: true, tos_risk: high,",
        "linkedin:  { enabled: true, tos_risk: low,",
    )
    with pytest.raises(ConfigError, match="linkedin must have tos_risk: high"):
        load_config(config_dir)


def test_every_source_must_be_listed(config_dir: Path) -> None:
    _replace(config_dir / "sources.yaml", "  github:    {", "  # github:  {")
    with pytest.raises(ConfigError, match="sources missing: github"):
        load_config(config_dir)


def test_missing_file(config_dir: Path) -> None:
    (config_dir / "icp.yaml").unlink()
    with pytest.raises(ConfigError, match=r"icp\.yaml"):
        load_config(config_dir)


def test_rate_policy_precedence(config_dir: Path) -> None:
    _replace(
        config_dir / "rate_limits.yaml",
        "domains: {}",
        "domains: { slow.example.com: { requests_per_minute: 1 } }",
    )
    limits = load_config(config_dir).rate_limits
    plain = limits.policy_for("other.com", SourceType.WEB)
    by_source = limits.policy_for("linkedin.com", SourceType.LINKEDIN)
    by_domain = limits.policy_for("slow.example.com", SourceType.LINKEDIN)
    assert plain.requests_per_minute == 20
    assert (by_source.requests_per_minute, by_source.max_retries) == (4, 1)
    assert (by_domain.requests_per_minute, by_domain.max_retries) == (1, 1)


def test_database_password_not_in_repr(config_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    url = "postgresql+asyncpg://gtm:s3cretpw@db.example.com/gtm"
    monkeypatch.setenv("GTM_DATABASE_URL", url)
    config = load_config(config_dir)
    assert config.settings.database_url == url
    assert "s3cretpw" not in repr(config)
    assert "s3cretpw" not in str(config.settings)
