"""T06-09, T06-14, T09-01. Повторный поиск и замена раньше подъехавшей машины."""

from datetime import timedelta

import pytest
from sqlalchemy import select

from app.core.errors import ServiceError
from app.dispatch.models import DriverOffer
from app.dispatch.search import Step
from app.drivers.positions import update_position
from app.drivers.schemas import PositionUpdate
from app.notifications.models import OutboxEvent
from app.orders.execution import Action
from app.orders.models import Assignment, Order, OrderEvent
from tests.auth_helpers import dispatcher_login
from tests.dispatch_helpers import issue, step
from tests.driver_helpers import point
from tests.factories import MOMENT
from tests.order_helpers import fake_router
from tests.transaction_helpers import (
    action,
    breakdown,
    driver_ref,
    offer,
    respond,
    trip,
)

pytestmark = pytest.mark.usefixtures("demo_auth", "clock")


async def pending(factory, oid):
    async with factory() as s:
        rows = await s.scalars(
            select(DriverOffer).where(
                DriverOffer.order_id == oid, DriverOffer.outcome == "pending"
            )
        )
        return rows.one()


@pytest.mark.parametrize("restart_late", [False, True])
async def test_stopwatch_and_rounds(independent_sessions, clock, restart_late):
    factory = independent_sessions
    token = await dispatcher_login(factory)
    async with factory.begin() as s:
        first, second, third, fourth = [await driver_ref(s, i) for i in range(3, 7)]
    oid, _, first_offer = await offer(factory, 1)
    router = fake_router()
    assert (await pending(factory, oid)).expires_at == MOMENT + timedelta(seconds=15)
    clock.now += timedelta(seconds=3)
    async with factory() as s:
        await respond(first, first_offer, accept=False)(s)
    assert await step(factory, oid, router) == Step.OFFERED
    waiting = await pending(factory, oid)
    assert waiting.position == 2 and waiting.expires_at == MOMENT + timedelta(
        seconds=18
    )
    if not restart_late:
        clock.now = MOMENT + timedelta(seconds=10)
        assert await step(factory, oid, router) == Step.WAITING
        assert (await pending(factory, oid)).expires_at - clock.now == timedelta(
            seconds=8
        )
    clock.now = MOMENT + timedelta(seconds=20 if restart_late else 18)
    assert await step(factory, oid, router) == Step.EXPIRED
    async with factory() as s:
        silence = await s.get(DriverOffer, waiting.id)
        assert silence.outcome == "expired" and silence.closed_at == clock.now
        assert silence.expires_at == waiting.expires_at
    assert await step(factory, oid, router) == Step.OFFERED
    offered = await pending(factory, oid)
    assert offered.position == 3 and offered.expires_at == clock.now + timedelta(
        seconds=15
    )
    clock.now += timedelta(seconds=3)
    async with factory() as s:
        assigned = await respond(third, offered.id)(s)
        assert assigned.order_id == oid
        row = (await s.scalars(select(Assignment))).one()
        assert row.assigned_at - MOMENT == timedelta(seconds=23 if restart_late else 21)

    # В раунде 2 снова можно предложить молчавшему, но отказ первого сохраняется.
    for number, driver, replacement in [
        (1, third, second),
        (2, second, fourth),
        (3, fourth, None),
    ]:
        decision = await breakdown(
            factory, driver, oid, assigned.assignment_id, None, token=token
        )
        async with factory() as s:
            await decision(s)
        if replacement is not None:
            await issue(factory, oid, router)
            new = await pending(factory, oid)
            assert new.round_no == number + 1 and new.position == 1
            async with factory() as s:
                assigned = await respond(replacement, new.id)(s)
                assert assigned.order_id == oid
    assert await step(factory, oid, router) == Step.INACTIVE
    async with factory() as observer:
        order = await observer.get(Order, oid)
        assert (
            order.status == "unfulfilled"
            and order.round_no == 3
            and order.version == 17
        )
        offers = (
            await observer.scalars(select(DriverOffer).order_by(DriverOffer.id))
        ).all()
        assert [o.outcome for o in offers] == [
            "declined",
            "expired",
            "accepted",
            "accepted",
            "accepted",
        ]
        assert [o.driver_id for o in offers] == [1, 2, 3, 2, 4]
        assert [o.round_no for o in offers] == [1, 1, 1, 2, 3]
        jobs = (
            await observer.scalars(select(Assignment).order_by(Assignment.id))
        ).all()
        assert len(jobs) == 3 and all(j.end_reason == "breakdown" for j in jobs)
        assert (
            await observer.scalars(
                select(OrderEvent.sequence).order_by(OrderEvent.sequence)
            )
        ).all() == list(range(1, 18))


async def test_new_arrival_restarts_wait(independent_sessions, clock):
    factory = independent_sessions
    async with factory.begin() as s:
        first = await driver_ref(s, 3)
        second = await driver_ref(s, 4)
    oid, _, old = await trip(factory, first, start=False)
    decision = await breakdown(factory, first, oid, old, None)
    async with factory() as s:
        await decision(s)
    await issue(factory, oid, fake_router())
    new = await pending(factory, oid)
    async with factory() as s:
        job = (await respond(second, new.id)(s)).assignment_id
        assert job != old
        with pytest.raises(ServiceError, match="assignment_inactive"):
            await action(first, old, Action.ARRIVE)(s)

    async def gps(no):
        async with factory() as s:
            update = await update_position(
                s, second, PositionUpdate(**point(clock.now, message_no=no))
            )
            assert update.accepted

    clock.now += timedelta(minutes=6)
    await gps(2)
    async with factory() as s:
        assert (await action(second, job, Action.ARRIVE)(s)).result == "arrived"
    clock.now += timedelta(minutes=1)
    report = action(second, job, Action.NO_SHOW)
    async with factory() as s:
        with pytest.raises(ServiceError, match="too_early"):
            await report(s)
    clock.now += timedelta(minutes=4)
    await gps(3)
    async with factory() as s:
        assert (await s.get(Order, oid)).status == "arrived"
    async with factory() as s:
        assert (await report(s)).result == "no_show"
    async with factory() as observer:
        assert (await observer.get(Assignment, old)).arrived_at == MOMENT
        assert (await observer.get(Assignment, job)).arrived_at == MOMENT + timedelta(
            minutes=6
        )
        order = await observer.get(Order, oid)
        assert order.status == "cancelled" and order.finish_reason == "no_show"
        assert order.finished_at == MOMENT + timedelta(minutes=11)
        assert (
            await observer.scalars(
                select(OutboxEvent.sequence)
                .where(OutboxEvent.recipient_id == first.user_id)
                .order_by(OutboxEvent.sequence)
            )
        ).all() == [2, 3, 4, 5, 6]
