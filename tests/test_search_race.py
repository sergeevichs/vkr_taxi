"""T06-10, T07-08, T09-02. Устаревший ответ не меняет ни очередь, ни паузу."""

import asyncio
from datetime import timedelta
from functools import partial

import pytest
from sqlalchemy import select

from app.dispatch.models import DriverOffer
from app.dispatch.search import Step, search_step
from app.drivers.positions import update_position
from app.drivers.schemas import PositionUpdate
from app.geo.osrm import RoutingError, RoutingFailure
from app.orders.models import Order, OrderEvent
from tests.driver_helpers import point
from tests.order_helpers import fake_router
from tests.transaction_helpers import book, driver_ref, offer, respond

pytestmark = pytest.mark.usefixtures("demo_auth", "clock")


@pytest.mark.parametrize("when", ["building", "issuing", "moved", "already_sent"])
@pytest.mark.parametrize("timeout", [True, False])
async def test_late_result(independent_sessions, clock, when, timeout):
    factory = independent_sessions
    async with factory.begin() as s:
        driver = await driver_ref(s, 3)
    oid, withdraw = await book(factory, 1)
    async with factory() as worker, factory() as other, factory() as observer:
        if when != "building":
            assert await search_step(worker, oid, fake_router()) == Step.BUILT

        async def late(start, end):
            assert not worker.in_transaction()
            if when == "moved":
                updated = await update_position(
                    other,
                    driver,
                    PositionUpdate(**point(clock.now, message_no=2, latitude=55.001)),
                )
                assert updated.accepted
            elif when == "already_sent":
                assert await search_step(other, oid, fake_router()) == Step.OFFERED
            else:
                assert (await withdraw(other)).status == "cancelled"
            if timeout:
                raise RoutingError(RoutingFailure.UNAVAILABLE)
            return 60

        router = fake_router()
        router.duration.side_effect = late
        async with asyncio.timeout(8):
            assert await search_step(worker, oid, router) == Step.STALE
        order = await observer.get(Order, oid)
        assert (
            not order.routing_retries
            and order.retry_at is None
            and order.dispatcher_reason is None
        )
        assert (order.candidate_queue is None) == (when == "building")
        assert order.last_position == int(when == "already_sent")
        assert order.status == (
            "searching" if when in ("moved", "already_sent") else "cancelled"
        )
        assert order.version == (1 if when == "moved" else 2)
        assert (await observer.scalar(select(DriverOffer)) is not None) == (
            when == "already_sent"
        )
        if when == "moved":
            router.duration.side_effect = None
            assert await search_step(worker, oid, router) == Step.OFFERED
            assert router.duration.await_args.args[0] == (41, 55.001)


@pytest.mark.parametrize("stage", ["building", "second"])
async def test_same_retry_twice(independent_sessions, race, clock, stage):
    factory = independent_sessions
    run, observer = race
    async with factory.begin() as s:
        first = await driver_ref(s, 3)
        if stage == "second":
            await driver_ref(s, 4)
    if stage == "building":
        oid, _ = await book(factory, 1)
    else:
        oid, _, offer_id = await offer(factory, 1)
        async with factory() as s:
            await respond(first, offer_id, accept=False)(s)
    router = fake_router()
    router.duration.side_effect = RoutingError(RoutingFailure.UNAVAILABLE)
    async with factory() as s:
        assert await search_step(s, oid, router) == Step.PAUSED
    clock.now += timedelta(seconds=2)
    barrier = asyncio.Barrier(2)

    async def fail(start, end):
        await barrier.wait()
        raise RoutingError(RoutingFailure.UNAVAILABLE)

    router.duration.side_effect = fail
    step = partial(search_step, order_id=oid, roads=router)
    results = await run(step, step)
    assert set(results) == {Step.STALE, Step.PAUSED}
    order = await observer.get(Order, oid)
    assert order.last_position == int(stage == "second")
    assert order.routing_retries == 1 and order.retry_at == clock.now + timedelta(
        seconds=5
    )
    assert order.dispatcher_reason is None
    clock.now += timedelta(seconds=5)
    router.duration.side_effect = None
    async with factory() as restarted:
        assert await step(restarted) == (
            Step.BUILT if stage == "building" else Step.OFFERED
        )
    await observer.refresh(order)
    assert (
        not order.routing_retries
        and order.retry_at is None
        and order.dispatcher_reason is None
    )
    assert (
        await observer.scalars(
            select(OrderEvent.event_type).order_by(OrderEvent.sequence)
        )
    ).all() == (
        ["created"]
        if stage == "building"
        else ["created", "offer_sent", "offer_declined", "offer_sent"]
    )
