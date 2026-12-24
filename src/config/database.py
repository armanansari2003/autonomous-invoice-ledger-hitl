from functools import lru_cache
from typing import Literal
from pydantic import Field, HttpUrl, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class DatabaseSettings(BaseSettings):
    # Environment
    app_env: Literal["development", "staging", "production"] = "production"

    # Neon.tech PostgreSQL
    neon_database_url: SecretStr = Field(..., description="Pooled PgBouncer URL (-pooler)")
    neon_direct_url: SecretStr = Field(..., description="Direct URL for migrations & setup")
    db_pool_min_size: int = Field(default=2, ge=1, le=20)
    db_pool_max_size: int = Field(default=15, ge=2, le=100)
    db_command_timeout: int = Field(default=30, ge=5)

    # Supabase Storage (Matched 100% with your .env)
    supabase_url: HttpUrl
    supabase_service_role_key: SecretStr
    supabase_storage_bucket: str = Field(..., min_length=3)
    supabase_archive_bucket: str | None = Field(default=None)
    supabase_signed_url_ttl: int = Field(default=3600, ge=60, le=604800)

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",  # .env mein baaki keys (jaise Gemini) hon toh bhi error nahi dega
    )

    @field_validator("neon_database_url")
    @classmethod
    def validate_neon_production_url(cls, v: SecretStr) -> SecretStr:
        url = v.get_secret_value()
        if "-pooler" not in url and "localhost" not in url:
            raise ValueError("NEON_DATABASE_URL must use Neon's '-pooler' endpoint.")
        if "sslmode=require" not in url and "localhost" not in url:
            raise ValueError("NEON_DATABASE_URL must enforce 'sslmode=require'.")
        return v


@lru_cache
def get_db_settings() -> DatabaseSettings:
    """Singleton database & storage settings."""
    return DatabaseSettings()
