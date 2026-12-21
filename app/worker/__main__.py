import asyncio

from app.db.session import engine, session_factory
from app.geo.osrm import open_router
from app.worker.runner import run


async def main() -> None:
    try:
        async with open_router() as roads:
            await run(session_factory, roads)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
