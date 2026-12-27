from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """RAM-only, zero-storage configuration loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    service_name: str = "doc-extractor-api"
    app_env: Literal["dev", "staging", "prod"] = "dev"
    api_prefix: str = "/v1"

    # PRD Cost & Abuse Limits
    max_file_size_mb: int = 10
    max_pages: int = 15
    request_timeout_seconds: int = 25
    rate_limit_per_ip_per_day: int = 5
    global_ai_daily_cap: int = 100

    # Strict CORS (comma-separated in env or JSON list)
    cors_origins: list[str] = ["http://localhost:3000", "http://127.0.0.1:3000"]

    # Optional Free-Tier AI Layer (only called for fields regex cannot find)
    ai_provider: Literal["none", "gemini", "groq"] = "none"
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-3.5-flash-lite"
    groq_api_key: str | None = None
    groq_model: str = "llama-3.1-8b-instant"


@lru_cache
def get_settings() -> Settings:
    return Settings()
