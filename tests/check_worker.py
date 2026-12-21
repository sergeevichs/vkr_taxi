"""Явный секундомер V05. Отдельный процесс worker, PostgreSQL, настоящие часы и OSRM."""

import asyncio
import multiprocessing
from contextlib import asynccontextmanager
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.auth.tokens import SessionRef
from app.db.clock import database_time
from app.db.testing import check_test_connection, get_test_database_url
from app.dispatch.models import DriverOffer
from app.drivers.positions import update_position
from app.drivers.schemas import PositionUpdate
from app.geo.catalog import get_catalog
from app.geo.osrm import open_router
from app.orders.models import Assignment, Order
from app.orders.registration import create_quote, register_order
from app.orders.schemas import QuoteInput
from app.worker.runner import run
from experiments.scenarios import FREE
from tests.driver_helpers import point
from tests.factories import add_on_shift, add_session, add_user
from tests.order_helpers import coords, places
from tests.transaction_helpers import respond


def _worker(schema, started):
    async def serve():
        engine = create_async_engine(
            get_test_database_url(),
            connect_args={"server_settings": {"search_path": schema}},
        )
        async with engine.connect() as c:
            await c.run_sync(check_test_connection)
            assert await c.scalar(text("select current_schema()")) == schema
        async with open_router() as roads:
            started.set()
            await run(async_sessionmaker(engine, expire_on_commit=False), roads)

    asyncio.run(serve())


@asynccontextmanager
async def separate_process(schema):
    context = multiprocessing.get_context("spawn")
    started = context.Event()
    process = context.Process(target=_worker, args=(schema, started))
    process.start()
    try:
        assert await asyncio.to_thread(started.wait, 15)
        yield
        assert process.is_alive()
    finally:
        if process.is_alive():
            process.terminate()
        await asyncio.to_thread(process.join, 5)
        assert not process.is_alive()
        process.close()


async def sent(factory, position):
    async with asyncio.timeout(30):
        while True:
            async with factory() as s:
                row = await s.scalar(
                    select(DriverOffer).where(DriverOffer.position == position)
                )
                if row:
                    assert row.outcome == "pending"
                    return row
            await asyncio.sleep(0.05)


async def until(factory, when):
    async with factory() as s:
        delta = when - await database_time(s)
    await asyncio.sleep(max(0, delta.total_seconds()))


@pytest.mark.parametrize("late", [False, True])
async def test_real_clock(independent_sessions, late):
    factory = independent_sessions
    async with factory() as s:
        schema = await s.scalar(text("select current_schema()"))
    assert schema.startswith("test_")
    async with separate_process(schema), open_router() as roads:
        drivers = {}
        async with factory.begin() as s:
            now = await database_time(s)
            for entry in FREE:
                driver, _, _, auth = await add_on_shift(
                    s,
                    entry.driver_id,
                    now=now - timedelta(seconds=entry.age_s),
                    origin=coords(entry.origin),
                )
                drivers[driver.id] = SessionRef(
                    driver.user_id, auth.id, auth.expires_at
                )
            user = await add_user(s, 10)
            auth = await add_session(s, user.id)
            auth.created_at, auth.expires_at = now, now + timedelta(days=7)
            passenger = SessionRef(user.id, auth.id, auth.expires_at)

        async with factory() as s:
            quote = await create_quote(
                s, passenger, QuoteInput(**places()), get_catalog(), roads
            )
            receipt = await register_order(s, passenger, uuid4(), quote.quote_id, roads)
            order = await s.get(Order, receipt.order_id)
        first = await sent(factory, 1)
        assert first.driver_id == 1
        await until(factory, first.sent_at + timedelta(seconds=3))
        async with factory() as s:
            await respond(drivers[1], first.id, accept=False)(s)
        second = await sent(factory, 2)
        assert (
            second.driver_id == 2
            and second.expires_at - second.sent_at == timedelta(seconds=15)
        )
        await until(factory, order.created_at + timedelta(seconds=10))

    if late:
        await until(factory, second.expires_at + timedelta(seconds=1))
    async with separate_process(schema):
        async with factory() as s:
            restart = await database_time(s)
        assert (restart > second.expires_at) == late
        for entry in FREE:
            lon, lat = coords(entry.origin)
            data = PositionUpdate(
                **point(
                    restart, message_no=2, longitude=lon, latitude=lat, accuracy_m=10
                )
            )
            async with factory() as s:
                assert (
                    await update_position(s, drivers[entry.driver_id], data)
                ).accepted
        third = await sent(factory, 3)
        assert third.driver_id == 3
        await until(factory, third.sent_at + timedelta(seconds=3))
        async with factory() as s:
            result = await respond(drivers[3], third.id)(s)
            job = await s.get(Assignment, result.assignment_id)
            expired = await s.get(DriverOffer, second.id)
            assert expired.expires_at == second.expires_at
            assert (
                expired.outcome == "expired" and expired.closed_at >= expired.expires_at
            )
            assert expired.closed_at <= third.sent_at and job.order_id == order.id
            assert (await s.scalars(select(Assignment))).one().id == job.id
            times = [
                first.sent_at,
                second.sent_at,
                restart,
                expired.expires_at,
                expired.closed_at,
                third.sent_at,
                job.assigned_at,
            ]
            print(
                "Водители 1, 2, 3. Выдачи 1–2, запуск, срок, закрытие, выдача 3, согласие (с)",
                [round((t - order.created_at).total_seconds(), 3) for t in times],
            )
