from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from fastmcp import Client

from src.mcp_server.mcp_config import ROLE_TOOL_PERMISSIONS, get_mcp_settings
from src.mcp_server.server import mcp

logger = logging.getLogger(__name__)


class MCPToolManager:
    """
    Production-grade Singleton MCP Client Manager with:
    1. Zero-Trust Role-Based Access Control (RBAC) enforcement
    2. Persistent FastMCP session reuse + auto-healing reconnect
    3. Hard execution timeout protection & millisecond audit telemetry
    """

    def __init__(self) -> None:
        self._settings = get_mcp_settings()
        self._client: Client | None = None
        self._session_lock = asyncio.Lock()
        self._cached_tool_schemas: list[dict[str, Any]] | None = None

    def _build_client(self) -> Client:
        """Creates an IN_MEMORY or REMOTE_HTTP FastMCP client based on settings."""
        if self._settings.mcp_transport_mode == "REMOTE_HTTP":
            if not self._settings.mcp_remote_url:
                raise ValueError(
                    "MCP_REMOTE_URL must be configured when MCP_TRANSPORT_MODE='REMOTE_HTTP'."
                )
            return Client(self._settings.mcp_remote_url)
        return Client(mcp)

    async def _ensure_connected(self) -> Client:
        """Lazily opens and reuses a persistent MCP protocol session."""
        if self._client is not None and self._client.is_connected():
            return self._client

        async with self._session_lock:
            if self._client is not None and self._client.is_connected():
                return self._client

            # Clean up any stale client reference before reconnecting
            if self._client is not None:
                try:
                    await self._client.__aexit__(None, None, None)
                except Exception:
                    pass
                self._client = None

            client = self._build_client()
            await client.__aenter__()
            self._client = client
            logger.info(
                "MCP persistent session established [mode=%s].",
                self._settings.mcp_transport_mode,
            )
            return self._client

    async def shutdown(self) -> None:
        """Gracefully closes the persistent MCP session (hook into FastAPI lifespan shutdown)."""
        async with self._session_lock:
            if self._client is not None:
                try:
                    await self._client.__aexit__(None, None, None)
                    logger.info("MCP persistent session closed cleanly.")
                except Exception as exc:
                    logger.warning("Error while closing MCP session: %s", exc)
                finally:
                    self._client = None

    def _authorize_tool(self, role: str, tool_name: str) -> tuple[bool, str]:
        """Enforces Zero-Trust Least Privilege RBAC before any MCP call leaves the worker."""
        allowed_tools = ROLE_TOOL_PERMISSIONS.get(role)
        if allowed_tools is None:
            return False, f"Unknown worker role '{role}' denied by MCP security policy."
        if tool_name not in allowed_tools:
            return (
                False,
                f"RBAC SECURITY VIOLATION: Role '{role}' is not authorized to invoke '{tool_name}'.",
            )
        return True, "AUTHORIZED"

    async def list_authorized_tools(self, role: str) -> list[dict[str, Any]]:
        """Fetches and caches MCP tool schemas once, returning only tools permitted for `role`."""
        allowed_tools = ROLE_TOOL_PERMISSIONS.get(role, frozenset())
        if not allowed_tools:
            return []

        if self._cached_tool_schemas is None:
            client = await self._ensure_connected()
            raw_tools = await asyncio.wait_for(
                client.list_tools(),
                timeout=self._settings.mcp_tool_timeout_seconds,
            )
            self._cached_tool_schemas = [
                {
                    "name": t.name,
                    "description": t.description or "",
                    "input_schema": getattr(t, "inputSchema", {}),
                }
                for t in raw_tools
            ]

        return [t for t in self._cached_tool_schemas if t["name"] in allowed_tools]

    async def execute_tool(
        self,
        *,
        role: str,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        """
        Executes an authorized MCP tool with RBAC guard, auto-healing transport retries,
        hard timeout enforcement, and structured dict response normalization.
        """
        authorized, auth_msg = self._authorize_tool(role, tool_name)
        if not authorized:
            logger.critical(auth_msg)
            return {
                "status": "SECURITY_DENIED",
                "message": auth_msg,
            }

        max_attempts = self._settings.mcp_max_retries + 1
        last_exc: Exception | None = None

        for attempt in range(1, max_attempts + 1):
            start_ts = time.perf_counter()
            try:
                client = await self._ensure_connected()
                call_result = await asyncio.wait_for(
                    client.call_tool(tool_name, arguments),
                    timeout=self._settings.mcp_tool_timeout_seconds,
                )
                elapsed_ms = (time.perf_counter() - start_ts) * 1000

                # FastMCP v3 exposes structured return values via `.data`
                payload = getattr(call_result, "data", None)
                if not isinstance(payload, dict):
                    payload = {"status": "OK", "result": payload}

                logger.info(
                    "MCP tool executed [role=%s, tool=%s, status=%s, latency=%.1fms]",
                    role,
                    tool_name,
                    payload.get("status", "OK"),
                    elapsed_ms,
                )
                return payload

            except TimeoutError as exc:
                last_exc = exc
                logger.error(
                    "MCP tool timeout after %.1fs [role=%s, tool=%s, attempt=%d/%d]",
                    self._settings.mcp_tool_timeout_seconds,
                    role,
                    tool_name,
                    attempt,
                    max_attempts,
                )
                # Force reconnect on next attempt in case transport hung
                self._client = None

            except Exception as exc:
                last_exc = exc
                logger.warning(
                    "MCP transport error [role=%s, tool=%s, attempt=%d/%d]: %s",
                    role,
                    tool_name,
                    attempt,
                    max_attempts,
                    exc,
                )
                self._client = None

        return {
            "status": "RETRYABLE_ERROR",
            "message": (
                f"MCP tool '{tool_name}' failed after {max_attempts} transport attempts: "
                f"{type(last_exc).__name__ if last_exc else 'UnknownError'}"
            ),
        }


# Process-wide singleton instance
_mcp_manager: MCPToolManager | None = None


def get_mcp_manager() -> MCPToolManager:
    """Returns the singleton MCPToolManager instance."""
    global _mcp_manager
    if _mcp_manager is None:
        _mcp_manager = MCPToolManager()
    return _mcp_manager
