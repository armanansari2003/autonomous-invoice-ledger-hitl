from __future__ import annotations

import logging
import os
from functools import lru_cache

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)

_DEFAULT_LANGSMITH_ENDPOINT = "https://langchain.com"


class LangSmithSettings(BaseSettings):
    """Typed configuration for LangSmith observability and LangGraph execution tracing."""

    langsmith_tracing: bool = Field(
        default=False,
        description="Enable or disable LangSmith trace export",
    )
    langsmith_api_key: SecretStr | None = Field(
        default=None,
        description="LangSmith Personal Access Token (lsv2_pt_...)",
    )
    langsmith_project: str = Field(
        default="autonomous-invoice-engine",
        description="Target project name in LangSmith dashboard",
    )
    langsmith_endpoint: str = Field(
        default=_DEFAULT_LANGSMITH_ENDPOINT,
        description="LangSmith ingestion API endpoint",
    )

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    @model_validator(mode="after")
    def _validate_api_key_when_enabled(self) -> LangSmithSettings:
        if self.langsmith_tracing:
            raw_key = (
                self.langsmith_api_key.get_secret_value().strip()
                if self.langsmith_api_key
                else ""
            )
            if not raw_key:
                logger.warning(
                    "LANGSMITH_TRACING=true but LANGSMITH_API_KEY is missing; disabling tracing."
                )
                self.langsmith_tracing = False
        return self


@lru_cache
def get_langsmith_settings() -> LangSmithSettings:
    """Singleton LangSmith configuration loader."""
    return LangSmithSettings()


def configure_langsmith_tracing() -> bool:
    """
    Exports validated LangSmith settings into `os.environ` so LangChain/LangGraph SDKs
    pick them up automatically across background tasks and worker threads.
    Returns `True` if tracing is active, `False` otherwise.
    """
    settings = get_langsmith_settings()
    api_key = (
        settings.langsmith_api_key.get_secret_value().strip()
        if settings.langsmith_api_key
        else ""
    )

    if not settings.langsmith_tracing or not api_key:
        os.environ["LANGSMITH_TRACING"] = "false"
        os.environ["LANGCHAIN_TRACING_V2"] = "false"
        return False

    project = (settings.langsmith_project or "autonomous-invoice-engine").strip()
    endpoint = (settings.langsmith_endpoint or _DEFAULT_LANGSMITH_ENDPOINT).strip()

    # Standard LangSmith v2 env vars
    os.environ["LANGSMITH_TRACING"] = "true"
    os.environ.setdefault("LANGSMITH_API_KEY", api_key)
    os.environ.setdefault("LANGSMITH_PROJECT", project)
    os.environ.setdefault("LANGSMITH_ENDPOINT", endpoint)

    # Legacy LangChain aliases for full backward compatibility
    os.environ["LANGCHAIN_TRACING_V2"] = "true"
    os.environ.setdefault("LANGCHAIN_API_KEY", api_key)
    os.environ.setdefault("LANGCHAIN_PROJECT", project)
    os.environ.setdefault("LANGCHAIN_ENDPOINT", endpoint)

    logger.info("LangSmith tracing enabled (project=%s).", project)
    return True
