from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration, read from the environment (or a local .env file)."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    github_token: SecretStr = Field(description="GitHub token; read-only public access is enough.")
    anthropic_api_key: SecretStr | None = Field(
        default=None, description="Enables the narrative endpoint. Without it that endpoint returns 503."
    )

    llm_model: str = "claude-opus-5-5"
    llm_effort: Literal["low", "medium", "high"] = "medium"
    llm_max_tokens: int = Field(default=16_000, ge=1_000, le=64_000)
    llm_daily_call_limit: int = Field(default=50, ge=0, description="Hard cap on paid LLM calls per UTC day.")
    llm_timeout_seconds: float = Field(default=120, gt=0)
    llm_refusal_fallback: bool = Field(
        default=True, description="Server-side fallback model if the main one declines (Opus/Sonnet/Fable models only)."
    )

    db_path: str = "data/insights.db"
    cache_ttl_seconds: int = Field(default=900, ge=0, description="How long a repo sync is reused before refreshing.")
    max_period_days: int = Field(default=180, ge=1, le=366)
    max_prs_per_sync: int = Field(default=2_000, ge=50, le=10_000)
    github_timeout_seconds: float = Field(default=30, gt=0)


    @field_validator("anthropic_api_key", mode="before")
    @classmethod
    def blank_key_means_none(cls, value):
        return None if value is None or not str(value).strip() else value


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]  # values come from the environment
