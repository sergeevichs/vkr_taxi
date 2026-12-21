"""Два исполнителя и отдельное чтение результата на PostgreSQL. G02, G03, G05."""

from datetime import timedelta
from functools import partial
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.auth.models import AuthSession
from app.auth.service import deactivate
from app.auth.tokens import SessionRef
from app.db.commands import IdempotencyRecord
from app.dispatcher.reviews import (
    DecisionResult,
    ReviewDecision,
    ReviewQuery,
    apply_decision,
)
from app.drivers.models import DriverPosition, DriverProfile, Vehicle
from app.drivers.positions import update_position
from app.drivers.profiles import submit_vehicle
from app.drivers.schemas import (
    OpenedShift,
    OpenShift,
    PositionResult,
    PositionUpdate,
    VehicleInfo,
    VehicleSubmission,
)
from app.drivers.shifts import open_shift
from app.users.models import User
from tests.auth_helpers import dispatcher_login
from tests.driver_helpers import CAR, opening, point
from tests.factories import MOMENT, add_driver, add_session, add_user

pytestmark = pytest.mark.usefixtures("demo_auth", "clock")


async def prepare(factory, number=1, *, sessions=1):
    async with factory.begin() as session:
        supervisor = await add_user(session, number + 10, dispatcher=True)
        driver, vehicle = await add_driver(session, number)
        for row in (driver, vehicle):
            row.reviewed_by = supervisor.id
            row.reviewed_at = MOMENT
            row.review_status = "approved"
        driver.selected_vehicle_id = vehicle.id
        refs = []
        for _ in range(sessions):
            auth = await add_session(session, driver.user_id)
            refs.append(
                SessionRef(driver.user_id, auth.id, MOMENT + timedelta(minutes=15))
            )
    return driver.id, vehicle.id, refs


@pytest.mark.parametrize("same_key", [True, False])
async def test_two_open_commands(independent_sessions, race, same_key):
    run, observer = race
    driver, car, (first, second) = await prepare(independent_sessions, sessions=2)
    key = uuid4()
    data = OpenShift(**opening(car))
    results = await run(
        partial(open_shift, ref=first, key=key, data=data),
        partial(open_shift, ref=second, key=key if same_key else uuid4(), data=data),
    )
    if same_key:
        assert results[0] == results[1] and isinstance(results[0], OpenedShift)
    else:
        assert results.count("shift_conflict") == 1
        assert sum(isinstance(item, OpenedShift) for item in results) == 1
    profile = await observer.get(DriverProfile, driver)
    assert profile.shift_no == 1 and profile.shift_state == "open"
    assert profile.position_session_id in {first.session_id, second.session_id}
    assert (
        await observer.scalar(select(func.count()).select_from(IdempotencyRecord)) == 1
    )


async def test_open_vs_deactivate(independent_sessions, race):
    run, observer = race
    driver, car, (ref,) = await prepare(independent_sessions)
    opened, disabled = await run(
        partial(open_shift, ref=ref, key=uuid4(), data=OpenShift(**opening(car))),
        partial(deactivate, ref=ref, key=uuid4()),
    )
    user = await observer.get(User, ref.user_id)
    auth = await observer.get(AuthSession, ref.session_id)
    profile = await observer.get(DriverProfile, driver)
    if disabled is None:
        assert opened == "session_invalid" and not user.is_active
        assert (
            auth.revoked_at == MOMENT
            and profile.shift_state == "closed"
            and profile.shift_no == 0
        )
    else:
        assert disabled == "shift_conflict" and isinstance(opened, OpenedShift)
        assert (
            user.is_active and auth.revoked_at is None and profile.shift_state == "open"
        )
    assert (
        await observer.scalar(select(func.count()).select_from(IdempotencyRecord)) == 1
    )


async def test_two_owners_submit_same_plate(independent_sessions, race):
    run, observer = race
    _, _, (first,) = await prepare(independent_sessions, 1)
    _, _, (second,) = await prepare(independent_sessions, 2)

    def submit(ref, plate):
        return partial(
            submit_vehicle,
            ref=ref,
            key=uuid4(),
            data=VehicleSubmission(**{**CAR, "plate": plate}),
        )

    results = await run(submit(first, "А003АА62"), submit(second, "a 003 aa 62"))
    assert results.count("vehicle_unavailable") == 1
    (saved,) = [result for result in results if isinstance(result, VehicleInfo)]
    assert (
        await observer.scalars(select(Vehicle.id).where(Vehicle.plate == "А003АА62"))
    ).all() == [saved.vehicle_id]
    assert (
        await observer.scalar(select(func.count()).select_from(IdempotencyRecord)) == 1
    )


async def test_dispatchers_cannot_decide_twice(independent_sessions, race):
    run, observer = race
    async with independent_sessions.begin() as setup:
        driver, _ = await add_driver(setup, 1)
    tokens = [await dispatcher_login(independent_sessions, i) for i in (10, 11)]
    commands = [
        partial(
            apply_decision,
            token=token,
            key=uuid4(),
            query=ReviewQuery(),
            target_id=driver.id,
            data=ReviewDecision(
                decision=decision, submission_no=1, reason="Исправить" if i else None
            ),
        )
        for i, (token, decision) in enumerate(
            zip(tokens, ("approve", "reject"), strict=True)
        )
    ]
    results = await run(*commands)
    assert results.count("review_conflict") == 1
    (result,) = [r for r in results if isinstance(r, DecisionResult)]
    profile = await observer.get(DriverProfile, driver.id)
    assert profile.review_status == result.outcome
    record = (await observer.scalars(select(IdempotencyRecord))).one()
    assert record.actor_id == profile.reviewed_by and record.response_status == 303


async def test_simultaneous_transfer(independent_sessions, race, clock):
    run, observer = race
    driver, car, (first, second, third) = await prepare(
        independent_sessions, sessions=3
    )
    async with independent_sessions() as setup:
        await open_shift(setup, first, uuid4(), OpenShift(**opening(car)))
        await update_position(
            setup, first, PositionUpdate(**point(clock.now, message_no=4))
        )
    clock.now += timedelta(seconds=31)
    data = PositionUpdate(**point(clock.now, message_no=5, claim_source=True))
    results = await run(
        partial(update_position, ref=second, data=data),
        partial(update_position, ref=third, data=data),
    )
    assert results.count("shift_conflict") == 1
    (index,) = [
        i
        for i, item in enumerate(results)
        if isinstance(item, PositionResult) and item.accepted
    ]
    assert (await observer.get(DriverProfile, driver)).position_session_id == (
        second,
        third,
    )[index].session_id
    assert (await observer.get(DriverPosition, driver)).message_no == 5


async def test_access_expires_while_waiting_for_profile(
    independent_sessions, ordered, clock
):
    run, observer = ordered
    driver, car, (ref,) = await prepare(independent_sessions)

    async def hold(s):
        async with s.begin():
            await s.get(DriverProfile, driver, with_for_update=True)

    def expire():
        clock.now = ref.expires_at

    _, result = await run(
        hold,
        partial(open_shift, ref=ref, key=uuid4(), data=OpenShift(**opening(car))),
        before_release=expire,
    )
    assert result == "session_invalid"
    assert (await observer.get(DriverProfile, driver)).shift_state == "closed"
    assert (
        await observer.scalar(select(func.count()).select_from(IdempotencyRecord)) == 0
    )
