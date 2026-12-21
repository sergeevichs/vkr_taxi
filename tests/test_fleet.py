"""Снимок реальной схемы для расчёта, очереди и проверки ответа."""

from datetime import timedelta
from unittest.mock import AsyncMock

import pytest

from app.dispatch.fleet import load_fleet
from app.dispatch.matching import eligible, ranked_candidates
from tests.factories import (
    MOMENT,
    add_assignment,
    add_offer,
    add_on_shift,
    add_order,
    add_user,
    add_vehicle,
)


async def test_selected_vehicle_assignment_and_next(session):
    passenger = await add_user(session, 4)
    driver, car, point, _ = await add_on_shift(session, 1)
    other = await add_vehicle(session, driver, 2)
    order = await add_order(session, (await add_user(session, 5)).id, "in_trip")
    pending = await add_offer(session, order.id, car, outcome="accepted")
    current = await add_assignment(session, pending)
    fleet = await load_fleet(session)
    assert len(fleet) == 1
    candidate = eligible(fleet[0], passenger.id, MOMENT)
    assert candidate.assignment_id == current.id
    assert candidate.dropoff == (41.01, 55.01)
    assert candidate.origin == (41.0, 55.0)
    assert candidate.vehicle_id == car.id != other.id
    assert eligible(fleet[0], driver.user_id, MOMENT) is None
    following = await add_order(session, (await add_user(session, 6)).id, "waiting")
    await add_assignment(
        session, await add_offer(session, following.id, car, outcome="accepted"), "next"
    )
    fleet = await load_fleet(session, driver_id=driver.id)
    assert len(fleet) == 1 and fleet[0].has_next
    assert eligible(fleet[0], passenger.id, MOMENT) is None


async def test_declined_is_local_to_order_expiry_and_answer(session):
    passenger = await add_user(session, 4)
    order = await add_order(session, passenger.id)
    other = await add_order(session, (await add_user(session, 5)).id)
    first, car, _, _ = await add_on_shift(session, 1)
    second, other_car, _, _ = await add_on_shift(session, 2)
    third, last_car, _, _ = await add_on_shift(session, 3)
    await add_offer(session, order.id, car, outcome="declined")
    await add_offer(session, order.id, other_car, position=2, outcome="expired")
    await add_offer(session, order.id, last_car, position=3, outcome="revoked")
    order.round_no = 2
    waiting = await add_offer(session, other.id, last_car)

    async def ids(order_id, now=MOMENT):
        rows = await load_fleet(session, order_id=order_id)
        result = await ranked_candidates(
            rows, passenger.id, now, (41.01, 55.01), AsyncMock(return_value=4)
        )
        return [r.candidate.driver_id for r in result]

    assert await ids(order.id) == [second.id]
    assert await ids(None) == [first.id, second.id]
    assert await ids(other.id) == [first.id, second.id]
    assert await ids(order.id, now=MOMENT + timedelta(seconds=15)) == [
        second.id,
        third.id,
    ]
    (facts,) = await load_fleet(session, driver_id=third.id, order_id=other.id)
    assert (
        eligible(facts, other.passenger_id, MOMENT, answering_offer_id=waiting.id)
        is not None
    )


@pytest.mark.parametrize(
    "change", ["shift", "source", "accuracy", "seen", "inactive", "unserviceable"]
)
async def test_fleet_excludes_stale_and_unusable_records(session, change):
    from app.users.models import User

    driver, vehicle, point, _ = await add_on_shift(session, 1)
    if change == "shift":
        driver.shift_no += 1
    elif change == "source":
        point.source = "simulator"
    elif change == "accuracy":
        point.accuracy_m = 80
    elif change == "seen":
        driver.last_seen_at = None
    elif change == "inactive":
        (await session.get(User, driver.user_id)).is_active = False
    else:
        vehicle.is_serviceable = False
    fleet = await load_fleet(session)
    assert (
        await ranked_candidates(
            fleet, 0, MOMENT, (41, 55), AsyncMock(side_effect=AssertionError)
        )
        == []
    )
