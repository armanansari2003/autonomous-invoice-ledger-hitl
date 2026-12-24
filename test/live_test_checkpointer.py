import asyncio
import sys
from src.multi_agents.checkpointer import checkpointer_health_check, lifespan_checkpointer

if sys.platform.startswith("win"):
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


async def main():
    async with lifespan_checkpointer() as saver:
        healthy = await checkpointer_health_check()
        print("Real Neon Healthy:", healthy, "| Saver:", type(saver).__name__)


asyncio.run(main())
