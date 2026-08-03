"""Typed settings, validated once at startup."""

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Every knob the service reads."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # LLM (optionally routed through the llm-gateway project via base_url)
    anthropic_api_key: SecretStr
    anthropic_base_url: str | None = None
    planner_model: str = "claude-sonnet-5-5"

    # Postgres: checkpoints (schema "checkpoints"), run metadata, and the analysed data
    database_url: str = "postgresql://analyst:analyst@localhost:5432/analyst"
    data_database_url: str = "postgresql://analyst_ro:analyst_ro@localhost:5432/analyst"
    statement_timeout_ms: int = Field(default=10_000, ge=100)
    max_rows: int = Field(default=500, ge=1, le=10_000)

    # Agent budget and approvals
    max_steps: int = Field(default=12, ge=1, le=50)
    approval_row_threshold: int = Field(default=100_000, ge=0)
    always_approve_code: bool = False  # forced True when env == "prod"

    # Sandbox
    sandbox_backend: Literal["docker", "e2b"] = "docker"
    sandbox_image: str = "durable-analyst-sandbox:latest"
    sandbox_timeout_s: int = Field(default=30, ge=1, le=600)
    sandbox_memory_mb: int = Field(default=512, ge=64)
    e2b_api_key: SecretStr | None = None

    # App
    host: str = "0.0.0.0"
    port: int = 8000
    log_level: str = "INFO"
    env: Literal["dev", "test", "prod"] = "dev"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide settings singleton."""
    return Settings()  # type: ignore[call-arg]
