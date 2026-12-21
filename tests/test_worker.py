"""T06-12, T09-01–03. Циклы на изолированной схеме с настоящими commit."""

import asyncio
from contextlib import asynccontextmanager, suppress
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.dispatch.models import DriverOffer
from app.drivers.models import DriverPosition
from app.geo.osrm import RoutingError, RoutingFailure
from app.notifications.models import OutboxEvent
from app.orders.execution import Action
from app.orders.models import Assignment, Order
from app.worker import runner
from app.worker.eta import refresh_eta
from tests.factories import MOMENT
from tests.order_helpers import fake_router
from tests.transaction_helpers import (
    action,
    book,
    close,
    driver_ref,
    offer,
    pair,
    respond,
)

pytestmark = pytest.mark.usefixtures("demo_auth", "clock")


@pytest.fixture
async def driver(independent_sessions, monkeypatch):
    monkeypatch.setattr(runner, "WORKER_INTERVAL_S", 0.02)
    async with independent_sessions.begin() as s:
        return await driver_ref(s, 3)


@asynccontextmanager
async def working(factory, roads):
    task = asyncio.create_task(runner.run(factory, roads))
    try:
        async with asyncio.timeout(5):
            yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


async def wait_for(factory, query):
    while True:
        async with factory() as s:
            row = await s.scalar(query)
            if row:
                return row
        await asyncio.sleep(0.01)


async def test_restart_expiry_last_candidate(independent_sessions, driver, clock):
    factory = independent_sessions
    oid, _ = await book(factory, 1)
    async with working(factory, fake_router()):
        sent = await wait_for(factory, select(DriverOffer))
    assert sent.expires_at == MOMENT + timedelta(seconds=15)
    clock.now += timedelta(seconds=10)
    async with factory() as s:
        assert not await runner.ready(s, include_eta=True)
        assert (await s.get(Order, oid)).status == "searching"
    clock.now += timedelta(seconds=10)
    async with working(factory, fake_router()):
        order = await wait_for(
            factory, select(Order).where(Order.status == "unfulfilled")
        )
        assert order.last_position == 1
        async with factory() as s:
            row = await s.get(DriverOffer, sent.id)
            assert row.expires_at == sent.expires_at
            assert row.closed_at == clock.now and row.outcome == "expired"


@pytest.mark.parametrize("second", [False, True])
async def test_restart_each_pause(independent_sessions, driver, clock, second):
    factory = independent_sessions
    if second:
        async with factory.begin() as s:
            await driver_ref(s, 4)
        oid, _, first = await offer(factory, 1)
        async with factory() as s:
            await respond(driver, first, accept=False)(s)
    else:
        oid, _ = await book(factory, 1)
    roads = fake_router()
    roads.duration.side_effect = RoutingError(RoutingFailure.UNAVAILABLE)
    query = select(Order).where(Order.id == oid)
    for count, seconds in enumerate([2, 5]):
        async with working(factory, roads):
            order = await wait_for(factory, query.where(Order.retry_at > clock.now))
        assert order.retry_at == clock.now + timedelta(seconds=seconds)
        assert order.routing_retries == count and order.last_position == int(second)
        assert (order.candidate_queue is not None) == second
        clock.now = order.retry_at - timedelta(microseconds=1)
        async with factory() as s:
            assert not await runner.ready(s, include_eta=True)
        clock.now = order.retry_at
    async with working(factory, roads):
        stopped = await wait_for(
            factory, query.where(Order.dispatcher_reason == "routing_error")
        )
    assert stopped.retry_at is None and stopped.routing_retries == 2
    assert stopped.last_position == int(second) and stopped.round_no == 1
    assert roads.duration.await_count == 3


@pytest.mark.parametrize("error", [False, True])
async def test_blocked_routing_allows_withdrawal_and_delivery(
    independent_sessions, driver, error
):
    factory = independent_sessions
    oid, withdraw = await book(factory, 1)
    started, release = asyncio.Event(), asyncio.Event()

    async def stalled(*args):
        started.set()
        await release.wait()
        if error:
            raise RoutingError(RoutingFailure.UNAVAILABLE)
        return 30

    roads = fake_router()
    roads.duration.side_effect = stalled
    async with working(factory, roads):
        await started.wait()
        async with factory() as s:
            assert (await withdraw(s)).status == "cancelled"
        await wait_for(
            factory,
            select(OutboxEvent).where(
                OutboxEvent.sequence == 2, OutboxEvent.published_at.is_not(None)
            ),
        )
        assert roads.duration.await_count == 1
        release.set()
        await asyncio.sleep(0.1)
    async with factory() as s:
        order = await s.get(Order, oid)
        assert order.status == "cancelled" and order.version == 2
        assert order.retry_at is None and order.candidate_queue is None
        assert not await s.scalar(select(DriverOffer))


async def test_eta_both_legs_closing_promoted_and_unknown(
    independent_sessions, driver, clock
):
    factory = independent_sessions
    _, current, oid, job_id, _ = await pair(factory, driver)
    roads = fake_router()
    async with factory() as s:
        await close(driver)(s)
        clock.now += timedelta(seconds=1)
        roads.duration.side_effect = [120, 1800]
        assert await refresh_eta(s, oid, roads)
        row = await s.get(Assignment, job_id)
        assert row.latest_eta_s == 1920 and row.eta_updated_at == clock.now
        assert row.initial_eta_s == 240 and row.initial_eta_as_of == MOMENT
        assert (await s.get(Order, oid)).version == 3
        assert [c.args for c in roads.duration.await_args_list] == [
            ((41, 55), (41.01, 55.01)),
            ((41.01, 55.01), (41, 55)),
        ]

    async with factory() as s:
        await action(driver, current, Action.COMPLETE)(s)
        clock.now += timedelta(seconds=2)
        roads.duration.side_effect = None
        assert await refresh_eta(s, oid, roads)
        assert roads.duration.await_count == 3
        fresh = clock.now
        clock.now += timedelta(seconds=1)
        roads.duration.side_effect = RoutingError(RoutingFailure.UNAVAILABLE)
        assert not await refresh_eta(s, oid, roads)
        job = await s.get(Assignment, job_id)
        assert job.latest_eta_s == 120 and job.eta_updated_at == fresh

    async with factory() as s:
        roads.duration.side_effect = RoutingError(RoutingFailure.NO_ROUTE)
        assert await refresh_eta(s, oid, roads)
        job = await s.get(Assignment, job_id)
        assert job.latest_eta_s is job.eta_updated_at is None
        assert job.initial_eta_s == 240 and job.kind == "current"
        assert (await s.get(Order, oid)).version == 4


@pytest.mark.parametrize(
    "change", ["promotion", "position", "stale", "fresher", "breakdown"]
)
async def test_late_eta_discarded(independent_sessions, driver, clock, change):
    factory = independent_sessions
    _, current, oid, job_id, _ = await pair(factory, driver)
    clock.now += timedelta(seconds=1)
    first = True

    async def delayed(*_):
        nonlocal first
        if not first:
            return 888
        first = False
        async with factory() as other:
            if change == "promotion":
                await action(driver, current, Action.COMPLETE)(other)
            elif change == "position":
                async with other.begin():
                    (await other.scalar(select(DriverPosition))).longitude = 41.02
            elif change == "stale":
                clock.now += timedelta(seconds=30)
            elif change == "fresher":
                clock.now += timedelta(seconds=1)
                assert await refresh_eta(other, oid, fake_router())
            else:
                await action(driver, current, Action.BREAKDOWN)(other)
        return 888

    roads = fake_router()
    roads.duration.side_effect = delayed
    async with factory() as s:
        assert not await refresh_eta(s, oid, roads)
        job = await s.get(Assignment, job_id)
        assert job.initial_eta_s == 240
        if change == "promotion":
            assert (
                job.kind == "current" and job.latest_eta_s is job.eta_updated_at is None
            )
        else:
            assert job.latest_eta_s == 240
            assert job.eta_updated_at == (clock.now if change == "fresher" else MOMENT)
    if change in ("stale", "breakdown"):
        async with factory() as s:
            assert not await refresh_eta(s, oid, roads)
            assert roads.duration.await_count == 2
