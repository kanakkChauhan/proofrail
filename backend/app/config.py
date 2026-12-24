"""Application configuration loaded from environment variables."""

from functools import lru_cache
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings for the Proofrail backend.

    Invariant: real secrets are never hardcoded here; defaults are local-dev only.
    Callers must extract secret values with `.get_secret_value()` only at the point
    of use and never log them.
    """

    model_config = SettingsConfigDict(
        env_file=("../.env", ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = (
        "postgresql+asyncpg://proofrail:proofrail_local_dev_only@localhost:5432/proofrail"
    )
    app_database_url: SecretStr = SecretStr(
        "postgresql+asyncpg://proofrail_app:proofrail_app_local_dev_only@localhost:5432/proofrail"
    )

    # Object storage (SeaweedFS S3)
    s3_endpoint_url: str = "http://127.0.0.1:8333"
    s3_bucket: str = "proofrail-dev"
    s3_access_key: str = "proofrail_dev_key"
    s3_secret_key: SecretStr = SecretStr("proofrail_dev_secret")
    s3_region: str = "us-east-1"
    s3_raw_key_template: str = "orgs/{org_id}/raw/{sha256}"

    # Upload validation & PDFium subprocess sandbox limits (D-008)
    max_upload_bytes: int = 20_971_520
    allowed_upload_mimes: tuple[str, ...] = (
        "application/pdf",
        "image/png",
        "image/jpeg",
    )
    sandbox_max_pages: int = 30
    sandbox_render_dpi: int = 150
    sandbox_max_pixels: int = 25_000_000
    sandbox_timeout_seconds: int = 60
    sandbox_cpu_seconds: int = 30
    sandbox_memory_mb: int = 2048

    # Auth, sessions, and CSRF (D-008)
    session_absolute_ttl_seconds: int = 28_800
    session_idle_ttl_seconds: int = 1_800
    session_cookie_name: str = "proofrail_session"
    session_cookie_samesite: Literal["lax", "strict", "none"] = "lax"
    session_cookie_secure: bool = False
    csrf_header_name: str = "X-CSRF-Token"
    auth_max_failed_attempts: int = 10
    auth_rate_limit_window_seconds: int = 900
    auth_lockout_seconds: int = 900

    # PostgreSQL job queue (D-008)
    job_lease_seconds: int = 60
    job_heartbeat_seconds: float = 20.0
    job_max_attempts: int = 5
    job_poll_interval_seconds: float = 1.0

    # Model calls (M3): real calls are opt-in and capped; 5_000_000 micro-USD = USD 5
    ai_real_calls_enabled: bool = False
    ai_monthly_budget_micro_usd: int = 5_000_000
    ai_extraction_max_output_tokens: int = 4096
    ai_gateway: Literal["rule_based", "gemini"] = "rule_based"
    ai_extraction_model_id: str = "rule-based-b1"
    gemini_api_key: SecretStr | None = None
    ai_allow_provider_data_use: bool = False
    ai_gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta"
    ai_request_timeout_seconds: float = 60.0
    # UNVERIFIED prices: left at zero until verified from the provider (M3-F)
    ai_input_micro_usd_per_mtok: int = 0
    ai_output_micro_usd_per_mtok: int = 0
    payee_hmac_key: SecretStr = SecretStr("dev-only-hmac-key-change-me")
    payment_bank_change_cooling_off_hours: int = 24
    payment_reconcile_timeout_seconds: int = 300
    dev_expose_challenge_code: bool = False
    account_enc_key: SecretStr | None = None
    app_env: Literal["dev", "test", "staging", "prod"] = "dev"
    allow_dev_account_enc_fallback: bool = True


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
