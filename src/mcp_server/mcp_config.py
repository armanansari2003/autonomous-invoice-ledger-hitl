from __future__ import annotations

from functools import lru_cache
from typing import Literal
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class MCPClientSettings(BaseSettings):
    """Production configuration and Zero-Trust RBAC policy for MCP Tool Manager."""

    mcp_transport_mode: Literal["IN_MEMORY", "REMOTE_HTTP"] = Field(
        default="IN_MEMORY",
        description="IN_MEMORY uses FastMCP direct protocol client; REMOTE_HTTP connects to external MCP URL.",
    )
    mcp_remote_url: str | None = Field(
        default=None,
        description="Remote MCP SSE/Streamable-HTTP endpoint if mcp_transport_mode == 'REMOTE_HTTP'.",
    )
    mcp_tool_timeout_seconds: float = Field(
        default=15.0,
        ge=1.0,
        le=120.0,
        description="Hard execution timeout per MCP tool invocation.",
    )
    mcp_max_retries: int = Field(
        default=2,
        ge=0,
        le=5,
        description="Transport-level retries if MCP session disconnects transiently.",
    )
# Optional .env overrides (Not required in .env for local/Render single-service deployment;
# uses safe built-in defaults above. Only set in .env if scaling MCP to a remote URL or tuning timeouts).
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


# Zero-Trust Role-Based Access Control (RBAC) Matrix
# Strictly enforces Least Privilege across all Multi-Agent Workers
ROLE_TOOL_PERMISSIONS: dict[str, frozenset[str]] = {
    "parser": frozenset(),  # 0 DB tools permitted
    "validator": frozenset({"check_business_duplicate_tool"}),  # Read-only duplicate gate
    "hitl_ledger": frozenset(
        {
            "commit_verified_invoice_tool",
            "reject_document_job_tool",
        }
    ),  # Atomic write/audit gates only
    "supervisor": frozenset(),  # Routing intelligence only
}


@lru_cache(maxsize=1)
def get_mcp_settings() -> MCPClientSettings:
    """Cached singleton accessor for MCP client settings."""
    return MCPClientSettings()
