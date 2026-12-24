from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

from langgraph.checkpoint.memory import MemorySaver


class _FakeCursor:
    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def execute(self, query: str):
        return None

    async def fetchone(self):
        return (1,)


class _FakeConn:
    def cursor(self):
        return _FakeCursor()


class _FakePool:
    def __init__(self, *args, **kwargs):
        self.closed = False
        self.open = AsyncMock(side_effect=self._on_open)
        self.close = AsyncMock(side_effect=self._on_close)

    async def _on_open(self, timeout=None):
        self.closed = False

    async def _on_close(self, timeout=None):
        self.closed = True

    @asynccontextmanager
    async def connection(self, timeout=None):
        if self.closed:
            raise RuntimeError("Pool is closed")
        yield _FakeConn()


async def run_all_checkpointer_tests() -> None:
    import src.multi_agents.checkpointer as cp_mod

    fake_settings = MagicMock()
    fake_settings.neon_direct_url.get_secret_value.return_value = (
        "postgres://user:pass@ep-test-123.us-east-2.aws.neon.tech/neondb"
    )
    fake_settings.db_pool_min_size = 2
    fake_settings.db_pool_max_size = 10
    fake_settings.db_command_timeout = 15

    # 1. Conninfo normalization + sslmode=require
    cp_mod.settings = fake_settings
    conninfo = cp_mod._build_direct_conninfo()
    assert conninfo.startswith("postgresql://"), f"Bad scheme: {conninfo}"
    assert "sslmode=require" in conninfo, f"Missing sslmode: {conninfo}"
    print("[PASS] 1. Direct conninfo normalization & sslmode=require")

    # 2. Custom checkpointer override (MemorySaver)
    mem = MemorySaver()
    got_custom = await cp_mod.get_checkpointer(custom_checkpointer=mem)
    assert got_custom is mem, "Custom checkpointer override failed"
    print("[PASS] 2. Custom checkpointer override (MemorySaver)")

    # 3. Singleton pool open, health check True, close & health check False
    await cp_mod.close_graph_checkpointer()
    assert await cp_mod.checkpointer_health_check() is False, "Expected False before open"

    with patch.object(cp_mod, "AsyncConnectionPool", _FakePool):
        saver_1 = await cp_mod.get_checkpointer()
        saver_2 = await cp_mod.get_checkpointer()
        assert saver_1 is saver_2, "Singleton checkpointer mismatch"
        assert await cp_mod.checkpointer_health_check() is True, "Expected True when pool open"
        print("[PASS] 3. Singleton pool open & DB health check True")

        # 4. Lifespan context manager opens & cleanly closes pool
        async with cp_mod.lifespan_checkpointer() as life_saver:
            assert life_saver is not None
            assert await cp_mod.checkpointer_health_check() is True

        assert await cp_mod.checkpointer_health_check() is False, "Expected False after lifespan exit"
        print("[PASS] 4. Lifespan open/close & DB health check False after shutdown")

    print("\nALL CHECKPOINTER TESTS PASSED - SAB OK HAI!")


if __name__ == "__main__":
    asyncio.run(run_all_checkpointer_tests())