"""Unit tests for M2 application settings and SecretStr masking."""

import pytest
from pydantic_settings import SettingsConfigDict

from app.config import Settings

_SETTING_ENV_VARS = (
    "DATABASE_URL",
    "APP_DATABASE_URL",
    "S3_ENDPOINT_URL",
    "S3_BUCKET",
    "S3_ACCESS_KEY",
    "S3_SECRET_KEY",
    "S3_REGION",
    "S3_RAW_KEY_TEMPLATE",
    "MAX_UPLOAD_BYTES",
    "ALLOWED_UPLOAD_MIMES",
    "SANDBOX_MAX_PAGES",
    "SANDBOX_RENDER_DPI",
    "SANDBOX_MAX_PIXELS",
    "SANDBOX_TIMEOUT_SECONDS",
    "SANDBOX_CPU_SECONDS",
    "SANDBOX_MEMORY_MB",
    "SESSION_ABSOLUTE_TTL_SECONDS",
    "SESSION_IDLE_TTL_SECONDS",
    "SESSION_COOKIE_NAME",
    "SESSION_COOKIE_SAMESITE",
    "SESSION_COOKIE_SECURE",
    "CSRF_HEADER_NAME",
    "JOB_LEASE_SECONDS",
    "JOB_HEARTBEAT_SECONDS",
    "JOB_MAX_ATTEMPTS",
    "JOB_POLL_INTERVAL_SECONDS",
    "AI_REAL_CALLS_ENABLED",
    "AI_MONTHLY_BUDGET_MICRO_USD",
    "AI_EXTRACTION_MAX_OUTPUT_TOKENS",
)


class IsolatedSettings(Settings):
    """Settings that never read a developer's .env file (test-only)."""

    model_config = SettingsConfigDict(env_file=None, extra="ignore")


def test_settings_defaults_isolated_from_dotenv(monkeypatch: pytest.MonkeyPatch) -> None:
    """Settings(_env_file=None) loads approved M2 defaults without reading .env."""
    for name in _SETTING_ENV_VARS:
        monkeypatch.delenv(name, raising=False)

    cfg = IsolatedSettings()

    assert cfg.s3_endpoint_url == "http://127.0.0.1:8333"
    assert cfg.s3_bucket == "proofrail-dev"
    assert cfg.s3_raw_key_template == "orgs/{org_id}/raw/{sha256}"
    assert cfg.max_upload_bytes == 20_971_520
    assert cfg.allowed_upload_mimes == ("application/pdf", "image/png", "image/jpeg")
    assert cfg.sandbox_max_pages == 30
    assert cfg.sandbox_render_dpi == 150
    assert cfg.sandbox_max_pixels == 25_000_000
    assert cfg.sandbox_timeout_seconds == 60
    assert cfg.sandbox_cpu_seconds == 30
    assert cfg.sandbox_memory_mb == 2048
    assert cfg.session_absolute_ttl_seconds == 28_800
    assert cfg.session_idle_ttl_seconds == 1_800
    assert cfg.session_cookie_samesite == "lax"
    assert cfg.session_cookie_secure is False
    assert cfg.csrf_header_name == "X-CSRF-Token"
    assert cfg.job_lease_seconds == 60
    assert cfg.job_heartbeat_seconds == 20
    assert cfg.job_max_attempts == 5
    assert cfg.job_poll_interval_seconds == 1.0
    assert cfg.ai_real_calls_enabled is False
    assert cfg.ai_monthly_budget_micro_usd == 5_000_000
    assert cfg.ai_extraction_max_output_tokens == 4096


def test_secret_fields_are_masked_in_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    """app_database_url and s3_secret_key use SecretStr and mask values in repr()."""
    for name in _SETTING_ENV_VARS:
        monkeypatch.delenv(name, raising=False)

    cfg = IsolatedSettings()
    rendered = repr(cfg)

    assert "proofrail_app_local_dev_only" not in rendered
    assert "proofrail_dev_secret" not in rendered
    assert cfg.app_database_url.get_secret_value().startswith("postgresql+asyncpg://proofrail_app:")
    assert cfg.s3_secret_key.get_secret_value() == "proofrail_dev_secret"
