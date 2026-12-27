"""Typed runtime settings via pydantic-settings (fail-fast in non-dev environments)."""
from __future__ import annotations

from typing import Literal

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_env: Literal["development", "test", "production"] = "development"
    log_level: str = "INFO"
    port: int = 8000

    database_url: str = "postgresql+asyncpg://ndr_user:ndr_local_dev_only@localhost:5434/ndr_rescue"
    database_url_direct: str = ""
    database_pool_mode: Literal["direct", "external"] = "direct"

    tms_base_url: str = "https://d2fx6o52qv8n2b.cloudfront.net"
    tms_live_api_key: str = ""
    tms_timeout_seconds: float = 10.0
    tms_turn_budget_seconds: float = 24.0
    tms_poll_rpm_limit: int = 15
    tms_key_rpm_limit: int = 30

    field_encryption_keys: str = ""
    phone_hash_pepper: str = ""
    ops_admin_token: str = ""
    internal_tick_secret: str = ""

    eval_hooks_enabled: bool = False
    llm_enabled: bool = False

    cors_allowed_origins: str = "http://localhost:5173"

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.cors_allowed_origins.split(",") if o.strip()]

    @property
    def direct_db_url(self) -> str:
        return self.database_url_direct or self.database_url

    @model_validator(mode="after")
    def _validate_production_secrets(self) -> Settings:
        if self.llm_enabled:
            raise ValueError(
                "LLM_ENABLED=true is blocked by default privacy policy (AGENTS.md SEC-01)."
            )
        if self.app_env == "production":
            missing: list[str] = []
            if not self.field_encryption_keys.strip():
                missing.append("FIELD_ENCRYPTION_KEYS")
            if len(self.phone_hash_pepper.strip()) < 16:
                missing.append("PHONE_HASH_PEPPER")
            if len(self.ops_admin_token.strip()) < 16:
                missing.append("OPS_ADMIN_TOKEN")
            if len(self.internal_tick_secret.strip()) < 16:
                missing.append("INTERNAL_TICK_SECRET")
            if missing:
                raise ValueError(f"Missing required production secrets: {missing}")
        return self
