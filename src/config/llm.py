from functools import lru_cache
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class LLMSettings(BaseSettings):
    # 1. Supervisor / Validator Agent Primary & Backup Models
    supervisor_api_key: SecretStr = Field(..., description="Primary API key for Supervisor/Validator")
    model_name_supervisor: str = Field(..., description="Primary model for Supervisor/Validator")

    supervisor_backup_api_key: SecretStr = Field(..., description="Backup API key for Supervisor/Validator")
    model_name_supervisor_backup: str = Field(..., description="Fallback model for Supervisor/Validator")

    # 2. Parser (Multimodal Document Extraction) Primary & Backup Models
    google_api_key: SecretStr = Field(..., description="Primary API key for Document Parser")
    model_name: str = Field(..., description="Primary multimodal model for Document Parser")

    backup_api_key: SecretStr = Field(..., description="Backup API key for Document Parser")
    model_name_backup: str = Field(..., description="Fallback multimodal model for Document Parser")

    # Optional Tier-3 Cross-Provider Fallback (e.g., OpenRouter / OpenAI)
    tertiary_api_key: SecretStr | None = Field(default=None, description="Optional non-Google fallback API key")
    model_name_tertiary: str = Field(default="gpt-4o-mini", description="Optional non-Google fallback model")
    tertiary_base_url: str | None = Field(default=None, description="Optional non-Google fallback base URL for API requests")

    # Runtime Controls
    llm_temperature: float = Field(default=0.0, ge=0.0, le=1.0)
    llm_max_retries: int = Field(default=1, ge=0, le=5)  # 2 se 1 kiya taaki 503 par turant backup switch ho
    llm_timeout_seconds: int = Field(default=45, ge=10, le=300)

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )


@lru_cache
def get_llm_settings() -> LLMSettings:
    """Singleton LLM & Agent model settings."""
    return LLMSettings()
