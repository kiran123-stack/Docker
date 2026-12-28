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

    # PRD & Cost-Protection Limits (strict 15-page cap, multi-row tables up to max_table_rows)
    max_file_size_mb: int = 10
    max_pages: int = 15
    max_table_rows: int = 1000
    request_timeout_seconds: int = 25
    max_concurrent_extractions: int = 3

    # Per-IP & Global Abuse / Cost Rate Limits (in-memory UTC)
    rate_limit_per_ip_per_day: int = 5
    rate_limit_per_ip_per_minute: int = 3
    global_daily_extraction_cap: int = 250
    ai_limit_per_ip_per_day: int = 3
    global_ai_daily_cap: int = 100
    global_ai_rpm_cap: int = 8
    global_ai_daily_token_cap: int = 150_000
    ai_max_output_tokens: int = 512

    # Set True when deployed behind a trusted reverse proxy (Render/Railway/Nginx)
    trust_proxy_headers: bool = False

    # Strict CORS — pass a JSON array in env, e.g. ["https://your-app.vercel.app"]
    cors_origins: list[str] = ["http://localhost:3000", "http://127.0.0.1:3000"]

    # Optional Free-Tier AI Layer (ONLY called when Python cannot solve a field/header)
    ai_provider: Literal["none", "gemini", "groq"] = "none"
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-3.5-flash-lite"
    groq_api_key: str | None = None
    groq_model: str = "openai/gpt-oss-20b"


@lru_cache
def get_settings() -> Settings:
    return Settings()
