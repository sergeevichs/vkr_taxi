"""М26–М32. V04, два заказа без второго согласия и альтернативные исходы."""

from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.auth.tokens import read_access
from app.core.errors import ServiceError
from app.drivers.models import Vehicle
from app.orders.execution import Action, CompleteTrip, execute
from app.orders.models import Assignment, Order, OrderEvent
from app.users.models import User
from tests.auth_helpers import check_error, headers
from tests.dispatch_helpers import (
    accepted,
    arrive,
    complete,
    drive,
    locate,
    respond,
    sent,
    start,
    state,
    underway,
)
from tests.driver_helpers import CLOSE, POSITION, point, ready_driver
from tests.order_helpers import ACTIVE, ORDERS, cancel, coords

pytestmark = pytest.mark.usefixtures("demo_auth", "clock", "roads")


async def test_two_full_trips(client, test_session_factory, crew, roads, clock):
    factory = test_session_factory
    a, job = await underway(client, factory, roads, crew)
    clock.now += timedelta(seconds=4)
    b, offer = await sent(client, factory, roads, crew, crew.second)
    key = str(uuid4())
    agreement = await respond(client, crew.driver, offer, key=key)
    assert (
        agreement.json()["kind"] == "next" and agreement.json()["status"] == "waiting"
    )
    following = agreement.json()["assignment_id"]
    waiting = (await client.get(ACTIVE, headers=headers(crew.second))).json()["order"]
    assert waiting["assignment"]["pickup_eta_s"] == 240
    snapshot = await state(client, crew.driver)
    assert (
        snapshot["current"]["assignment_id"] == job
        and snapshot["next"]["assignment_id"] == following
    )
    assert not snapshot["next"]["allowed_actions"]
    check_error(
        await drive(client, crew.driver, following, "arrive"),
        409,
        "transition_forbidden",
    )
    check_error(await cancel(client, crew.first, a), 409, "transition_forbidden")
    clock.now += timedelta(seconds=3)
    done_key = str(uuid4())
    result = await complete(client, crew, job, key=done_key)
    assert result.json() == {"order_id": a, "status": "completed", "version": 6}
    assert (await complete(client, crew, job, key=done_key)).json() == result.json()
    check_error(await complete(client, crew, job), 409, "assignment_inactive")
    check_error(
        await complete(client, crew, following, key=done_key),
        409,
        "idempotency_conflict",
    )
    assert (
        await respond(client, crew.driver, offer, key=key)
    ).json() == agreement.json()
    courier = await state(client, crew.driver)
    assert courier["next"] is None and courier["current"]["assignment_id"] == following
    assert (
        courier["current"]["status"] == "en_route"
        and courier["current"]["kind"] == "current"
    )
    passenger = (await client.get(ACTIVE, headers=headers(crew.second))).json()["order"]
    car = passenger["assignment"]
    assert (
        car["assignment_id"] == following and car["current_since"] != car["assigned_at"]
    )
    assert car["pickup_eta_s"] is None and car["eta_updated_at"] is None
    await arrive(client, crew, following)
    await start(client, crew, following)
    assert (await complete(client, crew, following)).json()["version"] == 7
    final = await state(client, crew.driver)
    assert final["current"] is None and final["next"] is None
    async with factory.begin() as s:
        rows = list(await s.scalars(select(Assignment).order_by(Assignment.id)))
        assert [x.id for x in rows] == [job, following]
        assert all(x.ended_at is not None for x in rows)
        assert rows[1].initial_eta_s == 240 and rows[1].latest_eta_s is None
        for oid in (a, b):
            events = (
                await s.scalars(
                    select(OrderEvent)
                    .where(OrderEvent.order_id == oid)
                    .order_by(OrderEvent.sequence)
                )
            ).all()
            expected = (
                ["created", "offer_sent", "assigned"]
                + (["pickup_started"] if oid == b else [])
                + ["arrived", "trip_started", "completed"]
            )
            assert [x.event_type for x in events] == expected
            assert [x.sequence for x in events] == list(range(1, len(expected) + 1))
            assert (await s.get(Order, oid)).version == len(expected)
        vehicle = await s.get(Vehicle, crew.vehicle_id)
        vehicle.color = "Другой"
        (await s.get(User, events[2].actor_id)).name = "Новое имя"
    history = (await client.get(f"{ORDERS}/{b}", headers=headers(crew.second))).json()
    assert (
        history["assignment"]["driver_name"] == "Анна"
        and history["assignment"]["color"] == "Белый"
    )
    assert (
        history["price_rub"] == 191
        and history["route_geometry"]["type"] == "LineString"
    )


async def test_complete_before_acceptance(client, test_session_factory, crew, roads):
    factory = test_session_factory
    _, job = await underway(client, factory, roads, crew)
    b, offer = await sent(client, factory, roads, crew, crew.second)
    assert (await complete(client, crew, job)).status_code == 200
    roads.duration.reset_mock()
    response = await respond(client, crew.driver, offer)
    assert (
        response.json()["kind"] == "current" and response.json()["status"] == "en_route"
    )
    roads.duration.assert_not_awaited()
    async with factory() as s:
        current = await s.get(Assignment, response.json()["assignment_id"])
        assert current.order_id == b and current.current_since == current.assigned_at
        assert (
            current.initial_eta_s
            is current.latest_eta_s
            is current.eta_updated_at
            is None
        )


@pytest.mark.parametrize("when", ["after", "before", "promoted"])
async def test_closing_with_two_and_cancellation(
    client, test_session_factory, crew, roads, when
):
    a, job = await underway(client, test_session_factory, roads, crew)
    b, following = await accepted(
        client, test_session_factory, roads, crew, crew.second
    )
    if when == "before":
        assert (await cancel(client, crew.second, b)).status_code == 200
    closing = await client.post(
        CLOSE, headers=headers(crew.driver), json={"shift_no": 1}
    )
    assert closing.json()["shift_state"] == "closing"
    if when == "after":
        assert (await cancel(client, crew.second, b)).status_code == 200
    if when != "promoted":
        driver = await state(client, crew.driver)
        assert driver["current"]["order_id"] == a and driver["next"] is None
    assert (await complete(client, crew, job)).status_code == 200
    if when == "promoted":
        assert (await state(client, crew.driver))["shift_state"] == "closing"
        assert (await cancel(client, crew.second, b)).status_code == 200
    driver = await state(client, crew.driver)
    assert (
        driver["shift_state"] == "closed"
        and driver["current"] is None
        and driver["next"] is None
    )
    async with test_session_factory() as s:
        assert (await s.get(Order, b)).status == "cancelled"
        assert (await s.get(Assignment, following)).ended_at is not None


@pytest.mark.parametrize(
    "action,body",
    [
        ("start", {"destination_confirmed": False}),
        ("start", {"destination_confirmed": 1}),
        ("start", {"destination_confirmed": True, "dropoff_id": "new"}),
        ("complete", {"cash_received": False}),
        ("complete", {"cash_received": "true"}),
        ("arrive", {"status": "arrived"}),
        ("no-show", {"role": "dispatcher"}),
        ("breakdown", {"driver_id": 4}),
    ],
)
async def test_action_input(client, crew, action, body):
    check_error(
        await drive(client, crew.driver, 1, action, body=body), 422, "invalid_input"
    )


async def test_arrival_and_no_show_boundaries(
    client, test_session_factory, crew, roads, clock
):
    oid, job = await accepted(client, test_session_factory, roads, crew)
    check_error(await drive(client, crew.first, job, "arrive"), 404, "not_found")
    check_error(
        await drive(
            client, crew.driver, job, "start", body={"destination_confirmed": True}
        ),
        409,
        "transition_forbidden",
    )
    await arrive(client, crew, job)
    clock.now += timedelta(seconds=299.999)
    early = await drive(client, crew.driver, job, "no-show")
    check_error(early, 409, "too_early")
    assert early.json()["error"]["details"] == {"eligible_at": "2026-01-01T00:05:00Z"}
    clock.now += timedelta(milliseconds=1)
    await locate(client, crew.driver, clock)
    result = await drive(client, crew.driver, job, "no-show")
    assert (
        result.json()["result"] == "no_show" and result.json()["status"] == "cancelled"
    )
    async with test_session_factory() as s:
        assert (await s.get(Order, oid)).finish_reason == "no_show"
        assert (await s.get(Assignment, job)).end_reason == "no_show"


@pytest.mark.parametrize(
    "delta,expected", [(0.001798, "arrived"), (0.0018, "review_requested")]
)
async def test_arrival_radius_and_cancel(
    client, test_session_factory, crew, roads, clock, delta, expected
):
    oid, job = await accepted(client, test_session_factory, roads, crew)
    lon, lat = coords()
    # Около 199,93 и 200,15 м к северу от места подачи.
    position = point(clock.now, message_no=2, longitude=lon, latitude=lat + delta)
    assert (
        await client.put(POSITION, headers=headers(crew.driver), json=position)
    ).json()["accepted"]
    result = await drive(client, crew.driver, job, "arrive")
    assert result.json()["result"] == expected
    assert (await cancel(client, crew.first, oid)).json()["status"] == "cancelled"
    async with test_session_factory() as s:
        event = (
            await s.scalars(select(OrderEvent).where(OrderEvent.sequence == 5))
        ).one()
        assert event.actor_id == read_access(crew.first).user_id
        assert event.from_status == ("arrived" if expected == "arrived" else "en_route")
        assert event.to_status == "cancelled" and event.assignment_id == job
        assert (await s.get(Order, oid)).dispatcher_reason is None


async def test_other_driver_cannot_see_or_change_assignment(
    client, test_session_factory, crew, roads
):
    factory = test_session_factory
    other, _, _ = await ready_driver(client, factory, crew.dispatcher, number=4)
    oid, offer_id = await sent(client, factory, roads, crew)
    check_error(await respond(client, other, offer_id), 404, "not_found")
    check_error(await respond(client, other, offer_id, "decline"), 404, "not_found")
    job = (await respond(client, crew.driver, offer_id)).json()["assignment_id"]
    for verb, data in (
        ("arrive", None),
        ("start", {"destination_confirmed": True}),
        ("complete", {"cash_received": True}),
        ("no-show", None),
        ("breakdown", {}),
    ):
        check_error(await drive(client, other, job, verb, body=data), 404, "not_found")
    check_error(
        await client.get(f"{ORDERS}/{oid}", headers=headers(other)), 404, "not_found"
    )
    assert (await state(client, other))["current"] is None
    own = (await state(client, crew.driver))["current"]
    assert own["version"] == 3 and own["status"] == "en_route"


async def test_service_requires_confirmation_and_replay_after_cancellation(
    client, test_session_factory, crew, roads
):
    oid, job = await accepted(client, test_session_factory, roads, crew)
    key = str(uuid4())
    arrived = await drive(client, crew.driver, job, "arrive", key=key)
    assert arrived.json()["status"] == "arrived"
    async with test_session_factory() as s:
        for action, data in (
            (Action.START, None),
            (Action.START, CompleteTrip(cash_received=True)),
            (Action.COMPLETE, None),
        ):
            with pytest.raises(ServiceError, match="invalid_input"):
                await execute(s, read_access(crew.driver), uuid4(), job, action, data)
    assert (await cancel(client, crew.first, oid)).status_code == 200
    assert (
        await drive(client, crew.driver, job, "arrive", key=key)
    ).json() == arrived.json()
    check_error(
        await drive(client, crew.driver, job, "arrive"), 409, "assignment_inactive"
    )
