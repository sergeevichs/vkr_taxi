"""Публикация одного ID в транзакции с отметкой outbox."""

import logging
from datetime import timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.policy import PUBLISH_RETRY_DELAYS_S
from app.db import clock
from app.notifications.models import OutboxEvent

CHANNEL = "taxi_events"
logger = logging.getLogger(__name__)


async def _notify(session: AsyncSession, row_id: int) -> None:
    await session.execute(select(func.pg_notify(CHANNEL, str(row_id))))


async def publish_one(factory: async_sessionmaker) -> bool:
    row_id = None
    try:
        async with factory() as session, session.begin():
            now = await clock.database_time(session)
            row = await session.scalar(
                select(OutboxEvent)
                .where(
                    OutboxEvent.published_at.is_(None),
                    or_(
                        OutboxEvent.next_attempt_at.is_(None),
                        OutboxEvent.next_attempt_at <= now,
                    ),
                )
                .order_by(OutboxEvent.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if row is None:
                return False
            row_id = row.id
            await _notify(session, row_id)
            row.published_at = await clock.database_time(session)
            row.next_attempt_at = None
            row.attempts += 1
    except Exception as exc:
        if row_id is None:
            raise
        # Даже при обрыве во время COMMIT источник истины — заново прочитанная строка.
        logger.warning(
            "Проверяем результат публикации %s (%s)", row_id, type(exc).__name__
        )
        async with factory() as session, session.begin():
            row = await session.get(OutboxEvent, row_id, with_for_update=True)
            if row and row.published_at is None:
                index = min(row.attempts, len(PUBLISH_RETRY_DELAYS_S) - 1)
                row.attempts += 1
                row.next_attempt_at = await clock.database_time(session) + timedelta(
                    seconds=PUBLISH_RETRY_DELAYS_S[index]
                )
    return True
