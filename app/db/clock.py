from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession


async def database_time(session: AsyncSession) -> datetime:
    """Реальный момент после ожидания блокировок, в UTC."""
    now = await session.scalar(select(func.clock_timestamp()))
    return now.astimezone(UTC)
