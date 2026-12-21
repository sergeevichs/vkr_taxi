"""Один процесс. Сроки и очередь хранятся в PostgreSQL, в памяти только активные шаги."""

import asyncio
import logging

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.policy import SYNC_INTERVAL_S, WORKER_INTERVAL_S
from app.db import clock
from app.dispatch.models import DriverOffer
from app.dispatch.rules import OfferOutcome
from app.dispatch.search import search_step
from app.geo.osrm import Osrm
from app.notifications.publish import publish_one
from app.orders.models import Order
from app.orders.rules import OrderStatus
from app.worker.eta import refresh_eta

logger = logging.getLogger(__name__)


async def ready(session: AsyncSession, *, include_eta: bool) -> list[tuple[int, bool]]:
    now = await clock.database_time(session)
    searching = Order.status == OrderStatus.SEARCHING
    due = and_(
        searching,
        or_(
            DriverOffer.expires_at <= now,
            and_(
                DriverOffer.id.is_(None),
                Order.dispatcher_reason.is_(None),
                or_(Order.retry_at.is_(None), Order.retry_at <= now),
            ),
        ),
    )
    if include_eta:
        due = or_(due, Order.status.in_([OrderStatus.WAITING, OrderStatus.EN_ROUTE]))
    result = await session.execute(
        select(Order.id, searching)
        .outerjoin(
            DriverOffer,
            and_(
                DriverOffer.order_id == Order.id,
                DriverOffer.outcome == OfferOutcome.PENDING,
            ),
        )
        .where(due)
        .order_by(Order.created_at, Order.id)
    )
    return [(oid, search) for oid, search in result]


async def _process(
    factory: async_sessionmaker, roads: Osrm, order_id: int, search: bool
) -> None:
    try:
        async with factory() as session:
            if search:
                await search_step(session, order_id, roads)
            else:
                await refresh_eta(session, order_id, roads)
    except Exception as exc:
        logger.error("Ошибка шага по заказу %s (%s)", order_id, type(exc).__name__)


async def orders(factory: async_sessionmaker, roads: Osrm) -> None:
    active: set[int] = set()
    loop = asyncio.get_running_loop()
    next_eta = 0
    async with asyncio.TaskGroup() as tasks:
        while True:
            try:
                include_eta = loop.time() >= next_eta
                async with factory() as session:
                    batch = await ready(session, include_eta=include_eta)
                if include_eta:
                    next_eta = loop.time() + SYNC_INTERVAL_S
                for order_id, search in batch:
                    if order_id not in active:
                        active.add(order_id)
                        task = tasks.create_task(
                            _process(factory, roads, order_id, search)
                        )
                        task.add_done_callback(
                            lambda _, oid=order_id: active.discard(oid)
                        )
            except Exception as exc:
                logger.error("Нет доступа к очереди (%s)", type(exc).__name__)
            await asyncio.sleep(WORKER_INTERVAL_S)


async def publications(factory: async_sessionmaker) -> None:
    while True:
        try:
            if await publish_one(factory):
                continue
        except Exception as exc:
            logger.error("Ошибка обработки уведомлений (%s)", type(exc).__name__)
        await asyncio.sleep(WORKER_INTERVAL_S)


async def run(factory: async_sessionmaker, roads: Osrm) -> None:
    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(orders(factory, roads))
        tasks.create_task(publications(factory))
