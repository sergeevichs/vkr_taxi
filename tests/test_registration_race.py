"""G04, G05, G16. Настоящие commit, проверки ожидания и позднего результата."""

import asyncio
from datetime import timedelta
from functools import partial
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.auth.service import deactivate
from app.auth.tokens import SessionRef
from app.core.errors import ServiceError
from app.db.commands import IdempotencyRecord
from app.drivers.models import DriverPosition, DriverProfile
from app.drivers.schemas import OpenShift
from app.drivers.shifts import open_shift
from app.geo.osrm import RoutingError, RoutingFailure
from app.notifications.models import OutboxEvent
from app.orders.models import Order, OrderEvent
from app.orders.registration import register_order
from app.orders.schemas import Receipt
from app.users.models import User
from tests.driver_helpers import opening
from tests.factories import MOMENT, add_on_shift, add_quote
from tests.order_helpers import fake_router

pytestmark = pytest.mark.usefixtures("clock")


@pytest.fixture
async def prepared(independent_sessions):
    async with independent_sessions.begin() as s:
        profile, car, _, auth = await add_on_shift(s, 1)
        profile.shift_state = "closed"
        profile.accepts_offers = False
        profile.position_session_id = profile.position_source = (
            profile.shift_opened_at
        ) = profile.last_seen_at = None
        driver, _, _, _ = await add_on_shift(s, 2)
        first = await add_quote(s, profile.user_id)
        second = await add_quote(s, profile.user_id)
    return (
        SessionRef(profile.user_id, auth.id, auth.expires_at),
        car.id,
        driver.id,
        first.id,
        second.id,
    )


@pytest.mark.parametrize(
    "case", ["same_intent", "same_quote", "two_quotes", "key_conflict"]
)
async def test_two_registrations(prepared, race, case):
    ref, _, _, first, second = prepared
    run, observer = race
    key = uuid4()
    ready = asyncio.Barrier(2)

    async def road(start, end):
        await ready.wait()
        return 12

    router = fake_router()
    router.duration.side_effect = road
    a, b = await run(
        partial(register_order, ref=ref, key=key, quote_id=first, roads=router),
        partial(
            register_order,
            ref=ref,
            key=key if case in ("same_intent", "key_conflict") else uuid4(),
            quote_id=second if case in ("two_quotes", "key_conflict") else first,
            roads=router,
        ),
    )
    if case == "same_intent":
        assert a == b and isinstance(a, Receipt)
    else:
        expected = {
            "same_quote": "quote_already_used",
            "two_quotes": "active_order_exists",
            "key_conflict": "idempotency_conflict",
        }
        assert expected[case] in (a, b)
        assert sum(isinstance(x, Receipt) for x in (a, b)) == 1
    for model in (Order, OrderEvent, OutboxEvent, IdempotencyRecord):
        assert await observer.scalar(select(func.count()).select_from(model)) == 1


@pytest.mark.parametrize("case", ["open", "deactivate"])
async def test_open_or_deactivate_against_confirmation(prepared, race, case):
    ref, car, _, quote_id, _ = prepared
    run, observer = race
    other = (
        partial(
            open_shift, ref=ref, key=uuid4(), data=OpenShift(**opening(car, shift_no=1))
        )
        if case == "open"
        else partial(deactivate, ref=ref, key=uuid4())
    )
    result, action = await run(
        partial(
            register_order, ref=ref, key=uuid4(), quote_id=quote_id, roads=fake_router()
        ),
        other,
    )
    user = await observer.get(User, ref.user_id)
    state = await observer.scalar(
        select(DriverProfile.shift_state).where(DriverProfile.user_id == ref.user_id)
    )
    order = await observer.scalar(select(Order))
    if order:
        assert action == "active_order_exists" and isinstance(result, Receipt)
        assert state == "closed" and user.is_active
    elif case == "open":
        assert state == "open" and result == "shift_conflict"
    else:
        assert not user.is_active and result == "session_invalid"


@pytest.mark.parametrize(
    "change", ["move_once", "move_twice", "disable", "same_point", "late_timeout"]
)
async def test_recheck_after_osrm(independent_sessions, prepared, change):
    ref, _, driver, qid, _ = prepared
    roads = fake_router()
    key = uuid4()
    async with independent_sessions() as session:

        async def route(start, end):
            assert not session.in_transaction()
            async with independent_sessions() as second:
                if change == "late_timeout":
                    saved = await register_order(second, ref, key, qid, fake_router())
                    assert saved.version == 1
                    raise RoutingError(RoutingFailure.UNAVAILABLE)
                async with second.begin():
                    profile = await second.get(
                        DriverProfile, driver, with_for_update=True
                    )
                    loc = await second.get(DriverPosition, driver, with_for_update=True)
                    loc.message_no += 1
                    if change == "disable":
                        profile.accepts_offers = False
                    if change == "move_twice" or (
                        change == "move_once" and roads.duration.await_count == 1
                    ):
                        loc.longitude += 0.1
            return 15

        roads.duration.side_effect = route
        if change in ("move_twice", "disable"):
            code = "temporarily_unavailable" if change == "move_twice" else "no_driver"
            with pytest.raises(ServiceError, match=code):
                await register_order(session, ref, key, qid, roads)
            assert await session.scalar(select(Order)) is None
            assert await session.scalar(select(IdempotencyRecord)) is None
        else:
            result = await register_order(session, ref, key, qid, roads)
            assert result.order_id == await session.scalar(select(Order.id))
        assert roads.duration.await_count == (2 if change.startswith("move") else 1)


async def test_deadline_after_wait_on_driver_row(prepared, ordered, clock):
    run, observer = ordered
    ref, _, driver, qid, _ = prepared

    async def hold(s):
        async with s.begin():
            await s.get(DriverProfile, driver, with_for_update=True)

    def expire():
        clock.now = MOMENT + timedelta(seconds=120)

    _, result = await run(
        hold,
        partial(
            register_order, ref=ref, key=uuid4(), quote_id=qid, roads=fake_router()
        ),
        before_release=expire,
    )
    assert result == "quote_expired"
    assert await observer.scalar(select(Order)) is None
