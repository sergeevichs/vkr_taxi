"""T07-03. Два реальных соединения и независимый наблюдатель."""

import asyncio

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.dispatch.models import DriverOffer
from app.notifications.models import OutboxEvent
from app.orders.models import Assignment, Order, OrderEvent
from tests.factories import (
    MOMENT,
    add_assignment,
    add_driver,
    add_offer,
    add_order,
    add_user,
)


@pytest.mark.parametrize(
    "first,rollback", [(0, False), (1, False), (0, True), (1, True)]
)
async def test_two_current_assignments_for_one_vehicle(
    independent_sessions: async_sessionmaker[AsyncSession], first: int, rollback: bool
) -> None:
    async with independent_sessions.begin() as setup:
        driver, car = await add_driver(setup, 1)
        orders = [await add_order(setup, (await add_user(setup, i)).id) for i in (2, 3)]
        for order in orders:
            setup.add(
                OrderEvent(
                    order_id=order.id,
                    sequence=1,
                    event_type="created",
                    occurred_at=MOMENT,
                    to_status="searching",
                )
            )

    async def insert(session, number):
        order = orders[number]
        offer = await add_offer(session, order.id, car, outcome="accepted")
        await session.execute(
            update(Order)
            .where(Order.id == order.id)
            .values(status="en_route", version=2)
        )
        job = await add_assignment(session, offer)
        session.add(
            OrderEvent(
                order_id=order.id,
                sequence=2,
                event_type="assigned",
                from_status="searching",
                to_status="en_route",
                occurred_at=MOMENT,
                assignment_id=job.id,
                offer_id=offer.id,
                actor_id=driver.user_id,
            )
        )
        await session.flush()
        session.add(
            OutboxEvent(
                order_id=order.id,
                sequence=2,
                recipient_id=order.passenger_id,
                payload={},
            )
        )
        await session.flush()

    async with (
        asyncio.timeout(12),
        independent_sessions() as a,
        independent_sessions() as b,
        independent_sessions() as observer,
    ):
        pids = [
            await s.scalar(text("SELECT pg_backend_pid()")) for s in (a, b, observer)
        ]
        assert len(set(pids)) == 3
        await insert(a, first)
        other = asyncio.create_task(insert(b, 1 - first))
        try:
            # Ждём именно блокировки второй вставки, а не случайной паузы.
            while not other.done():
                blocked = await observer.scalar(
                    text("SELECT :first = ANY(pg_blocking_pids(:second))"),
                    {"first": pids[0], "second": pids[1]},
                )
                if blocked:
                    break
                await asyncio.sleep(0.01)
            else:
                await other
                pytest.fail("Вторая вставка не ждала первую транзакцию")
            if rollback:
                await a.rollback()
                await other
                await b.commit()
            else:
                await a.commit()
                with pytest.raises(IntegrityError) as error:
                    await other
                violation = error.value.orig.__cause__
                assert violation.sqlstate == "23505"
                assert violation.constraint_name in {
                    "uq_assignments_active_driver_kind",
                    "uq_assignments_active_vehicle_kind",
                }
                print("T07-03", violation.sqlstate, violation.message)
                await b.rollback()
        finally:
            if not other.done():
                other.cancel()
            await asyncio.gather(other, return_exceptions=True)

        await observer.rollback()
        winner = orders[1 - first if rollback else first].id
        states = {
            row.id: (row.status, row.version)
            for row in await observer.scalars(select(Order))
        }
        assert states.pop(winner) == ("en_route", 2)
        assert list(states.values()) == [("searching", 1)]
        for model in (DriverOffer, Assignment, OutboxEvent):
            assert (await observer.scalars(select(model.order_id))).all() == [winner]
        assert (
            await observer.scalars(
                select(OrderEvent.order_id).where(OrderEvent.sequence == 2)
            )
        ).all() == [winner]
