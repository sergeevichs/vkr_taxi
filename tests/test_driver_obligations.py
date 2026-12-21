"""М06, М21–М25, Д08 на подготовленных обязательствах."""

from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from app.core.errors import ServiceError
from app.db.commands import Command, IdempotencyRecord
from app.dispatch.models import DriverOffer
from app.dispatcher.reviews import ReviewQuery, Serviceability, apply_decision
from app.drivers.models import DriverProfile, Vehicle
from app.drivers.profiles import set_serviceability
from app.drivers.shifts import finish_closing
from app.notifications.models import OutboxEvent
from app.orders.events import record_event
from app.orders.models import Assignment, EventType, Order, OrderEvent
from tests.auth_helpers import API, check_error, dispatcher_login, headers
from tests.driver_helpers import (
    AVAILABILITY,
    CLOSE,
    HEARTBEAT,
    OPEN,
    POSITION,
    STATE,
    opening,
    point,
    ready_driver,
)
from tests.factories import MOMENT, add_assignment, add_offer, add_order, add_user

pytestmark = pytest.mark.usefixtures("demo_auth")


@pytest.fixture
async def ready(client, test_session_factory, clock):
    dispatcher = await dispatcher_login(test_session_factory)
    token, driver, car = await ready_driver(client, test_session_factory, dispatcher)
    return token, driver, car, dispatcher


@pytest.fixture
async def shift(client, ready, clock):
    token, driver, car, dispatcher = ready
    assert (
        await client.post(OPEN, headers=headers(token), json=opening(car))
    ).status_code == 200
    assert (
        await client.put(POSITION, headers=headers(token), json=point(clock.now))
    ).json()["accepted"]
    enabled = {"shift_no": 1, "accepts_offers": True}
    assert (
        await client.put(AVAILABILITY, headers=headers(token), json=enabled)
    ).json() == enabled
    return ready


async def seed_offer(session, vehicle_id, number=2):
    vehicle = await session.get(Vehicle, vehicle_id)
    passenger = await add_user(session, number)
    order = await add_order(session, passenger.id)
    order.candidate_queue = [{"driver_id": vehicle.driver_id, "vehicle_id": vehicle.id}]
    order.last_position = 1
    order.version = 2
    offer = await add_offer(session, order.id, vehicle)
    session.add_all(
        [
            OrderEvent(
                order_id=order.id,
                sequence=1,
                event_type="created",
                to_status="searching",
                occurred_at=MOMENT,
            ),
            OrderEvent(
                order_id=order.id,
                sequence=2,
                event_type="offer_sent",
                from_status="searching",
                to_status="searching",
                offer_id=offer.id,
                occurred_at=MOMENT,
            ),
        ]
    )
    return order, offer


async def seed_assignment(session, vehicle_id, number, status, kind="current"):
    vehicle = await session.get(Vehicle, vehicle_id)
    passenger = await add_user(session, number)
    order = await add_order(session, passenger.id, status)
    offer = await add_offer(session, order.id, vehicle, outcome="accepted")
    job = await add_assignment(session, offer, kind)
    if status in ("arrived", "in_trip"):
        job.arrived_at = MOMENT
    return order, job


@pytest.mark.parametrize("close", [False, True])
@pytest.mark.parametrize("elapsed,outcome", [(14.999, "revoked"), (15, "expired")])
async def test_stop_offers_once(
    shift, client, test_session_factory, clock, close, elapsed, outcome
):
    token, driver, car, _ = shift
    async with test_session_factory.begin() as session:
        order, offer = await seed_offer(session, car)
    clock.now += timedelta(seconds=elapsed)
    access = headers(token)
    visible = (await client.get(STATE, headers=access)).json()["offer"]
    if outcome == "expired":
        assert visible is None
    else:
        assert visible["offer_id"] == offer.id and visible["version"] == 2
        assert visible["pickup"] == {
            "display_address": "Тестовая точка А",
            "point": {"type": "Point", "coordinates": [41, 55]},
        }
        assert "passenger_id" not in visible and "phone" not in visible
    if close:
        method, path, data = client.post, CLOSE, {"shift_no": 1}
    else:
        method, path, data = (
            client.put,
            AVAILABILITY,
            {"shift_no": 1, "accepts_offers": False},
        )
    result = await method(path, headers=access, json=data)
    assert result.status_code == 200
    clock.now += timedelta(seconds=1)
    replay = await method(path, headers=access, json=data)
    assert replay.status_code == 200 and result.json() == replay.json()
    state = (await client.get(STATE, headers=access)).json()
    assert state["offer"] is None and not state["accepts_offers"]
    assert state["shift_state"] == ("closed" if close else "open")
    async with test_session_factory() as session:
        updated = await session.get(Order, order.id)
        assert (
            updated.status,
            updated.version,
            updated.last_position,
            updated.round_no,
        ) == ("searching", 3, 1, 1)
        closed = await session.get(DriverOffer, offer.id)
        assert closed.outcome == outcome and closed.closed_at == MOMENT + timedelta(
            seconds=elapsed
        )
        events = (
            await session.scalars(select(OrderEvent).order_by(OrderEvent.sequence))
        ).all()
        assert [e.sequence for e in events] == [1, 2, 3]
        event = events[-1]
        assert event.event_type == f"offer_{outcome}" and event.offer_id == offer.id
        assert event.from_status == event.to_status == "searching"
        assert event.occurred_at == closed.closed_at
        recipient = (await session.get(DriverProfile, driver)).user_id
        signal = (await session.scalars(select(OutboxEvent))).one()
        assert (signal.recipient_id, signal.order_id, signal.sequence) == (
            recipient,
            order.id,
            3,
        )
        assert signal.payload == {
            "type": "offer.changed",
            "event_id": event.id,
            "version": 3,
            "offer_id": offer.id,
            "order_id": order.id,
            "occurred_at": event.occurred_at.isoformat().replace("+00:00", "Z"),
        }
        saved = await session.scalar(
            select(IdempotencyRecord).where(
                IdempotencyRecord.request_key == UUID(access["Idempotency-Key"])
            )
        )
        assert (
            saved.response_body == result.json()
            and saved.created_at == event.occurred_at
        )


async def test_rollback_before_receipt(
    shift, client, test_session_factory, monkeypatch
):
    token, driver, car, _ = shift
    async with test_session_factory.begin() as session:
        order, offer = await seed_offer(session, car)
    access = headers(token)

    def fail(*args):
        raise RuntimeError("Искусственный сбой записи квитанции")

    with monkeypatch.context() as patch:
        patch.setattr(Command, "save", fail)
        with pytest.raises(RuntimeError, match="Искусственный"):
            await client.post(CLOSE, headers=access, json={"shift_no": 1})
    async with test_session_factory() as session:
        profile = await session.get(DriverProfile, driver)
        assert profile.shift_state == "open" and profile.accepts_offers
        assert (await session.get(DriverOffer, offer.id)).outcome == "pending"
        assert (await session.get(Order, order.id)).version == 2
        assert await session.scalar(select(func.count()).select_from(OrderEvent)) == 2
        assert await session.scalar(select(func.count()).select_from(OutboxEvent)) == 0
        assert (
            await session.scalar(
                select(IdempotencyRecord).where(
                    IdempotencyRecord.request_key == UUID(access["Idempotency-Key"])
                )
            )
            is None
        )
    assert (
        await client.post(CLOSE, headers=access, json={"shift_no": 1})
    ).status_code == 200


async def test_current_and_next_snapshot_while_closing(
    shift, client, test_session_factory, clock
):
    token, driver, car, _ = shift
    async with test_session_factory.begin() as session:
        current, job1 = await seed_assignment(session, car, 2, "in_trip")
        following, job2 = await seed_assignment(session, car, 3, "waiting", "next")
    assert (
        await client.post(CLOSE, headers=headers(token), json={"shift_no": 1})
    ).json() == {"shift_no": 1, "shift_state": "closing"}
    state = (await client.get(STATE, headers=headers(token))).json()
    assert not state["accepts_offers"] and state["can_send_position"]
    assert (
        state["current"]["order_id"] == current.id
        and state["current"]["assignment_id"] == job1.id
    )
    assert state["current"]["allowed_actions"] == ["complete", "breakdown"]
    assert (
        state["next"]["order_id"] == following.id
        and state["next"]["assignment_id"] == job2.id
    )
    assert state["next"]["allowed_actions"] == [] and state["next"]["kind"] == "next"
    for item in (state["current"], state["next"]):
        assert item["route_geometry"] == {
            "type": "LineString",
            "coordinates": [[41, 55], [41.01, 55.01]],
        }
        assert item["dropoff"]["point"]["coordinates"] == [41.01, 55.01]
        assert not {
            "passenger_id",
            "phone",
            "candidate_queue",
            "reviewed_by",
            "driver_id",
        } & set(item)
    check_error(
        await client.put(
            AVAILABILITY,
            headers=headers(token),
            json={"shift_no": 1, "accepts_offers": True},
        ),
        409,
        "shift_conflict",
    )
    check_error(
        await client.post(f"{API}/me/deactivate", headers=headers(token)),
        409,
        "shift_conflict",
    )
    assert (
        await client.post(HEARTBEAT, headers=headers(token), json={"shift_no": 1})
    ).status_code == 204
    assert (
        await client.put(
            POSITION, headers=headers(token), json=point(clock.now, message_no=2)
        )
    ).json()["accepted"]
    # Состояния после освобождения каждого места. Сами команды поездки проверяются в P10.
    for job, expected in ((job2, "closing"), (job1, "closed")):
        async with test_session_factory.begin() as session:
            row = await session.get(Assignment, job.id)
            order = await session.get(Order, row.order_id)
            order.status = "cancelled" if row.kind == "next" else "completed"
            row.ended_at = order.finished_at = clock.now
            row.end_reason = order.finish_reason = order.status
            await finish_closing(session, await session.get(DriverProfile, driver))
        state = (await client.get(STATE, headers=headers(token))).json()
        assert state["shift_state"] == expected and state["next"] is None
    assert (
        state["current"] is None
        and state["position_source"] is None
        and not state["can_send_position"]
    )


async def test_no_show_timer_and_breakdown(shift, client, test_session_factory, clock):
    token, _, car, _ = shift
    async with test_session_factory.begin() as session:
        order, _ = await seed_assignment(session, car, 2, "arrived")
    state = (await client.get(STATE, headers=headers(token))).json()["current"]
    assert state["no_show_available_at"] == "2026-01-01T00:05:00Z"
    assert state["allowed_actions"] == ["start", "breakdown"]
    clock.now += timedelta(seconds=300)
    assert (
        "no_show"
        in (await client.get(STATE, headers=headers(token))).json()["current"][
            "allowed_actions"
        ]
    )
    async with test_session_factory.begin() as session:
        (await session.get(Order, order.id)).dispatcher_reason = "breakdown"
        set_serviceability(await session.get(Vehicle, car), False)
        (await session.scalar(select(DriverProfile))).accepts_offers = False
    check_error(
        await client.put(
            AVAILABILITY,
            headers=headers(token),
            json={"shift_no": 1, "accepts_offers": True},
        ),
        409,
        "vehicle_unavailable",
    )
    assert not (await client.get(STATE, headers=headers(token))).json()["current"][
        "allowed_actions"
    ]


@pytest.mark.parametrize("pending", [True, False])
async def test_existing_rows_block_service_open_and_deactivation(
    ready, client, test_session_factory, pending
):
    token, _, car, dispatcher = ready
    async with test_session_factory.begin() as session:
        if pending:
            await seed_offer(session, car)
        else:
            await seed_assignment(session, car, 2, "en_route")
    async with test_session_factory() as session:
        with pytest.raises(ServiceError, match="vehicle_unavailable"):
            await apply_decision(
                session,
                dispatcher,
                uuid4(),
                ReviewQuery(kind="vehicle"),
                car,
                Serviceability(is_serviceable=False, expected_service_version=1),
            )
    check_error(
        await client.post(OPEN, headers=headers(token), json=opening(car)),
        409,
        "shift_conflict",
    )
    check_error(
        await client.post(f"{API}/me/deactivate", headers=headers(token)),
        409,
        "shift_conflict",
    )
    assert (await client.get(f"{API}/me", headers=headers(token))).status_code == 200


async def test_event_pair_must_match(shift, test_session_factory):
    _, _, car, _ = shift
    async with test_session_factory.begin() as session:
        order, job = await seed_assignment(session, car, 2, "en_route")
        other = await add_offer(
            session,
            order.id,
            await session.get(Vehicle, car),
            outcome="revoked",
            round_no=2,
        )
        with pytest.raises(ValueError, match="Назначение"):
            await record_event(
                session,
                order,
                event_type=EventType.ASSIGNED,
                now=MOMENT,
                actor_id=None,
                from_status="searching",
                recipients=set(),
                offer=other,
                assignment=job,
            )
        assert order.version == 1


async def test_state_only_own_trip_and_own_offer(client, shift, test_session_factory):
    token, _, car, dispatcher = shift
    second, _, second_car = await ready_driver(
        client, test_session_factory, dispatcher, number=4
    )
    assert (
        await client.post(OPEN, headers=headers(second), json=opening(second_car))
    ).status_code == 200
    async with test_session_factory.begin() as session:
        trip, _ = await seed_assignment(session, car, 2, "in_trip")
        offered, offer = await seed_offer(session, car, 3)
        other, _ = await seed_assignment(session, second_car, 5, "en_route")
    own = (await client.get(STATE, headers=headers(token))).json()
    assert own["current"]["order_id"] == trip.id
    assert own["next"] is None
    assert (
        own["offer"]["order_id"] == offered.id and own["offer"]["offer_id"] == offer.id
    )
    foreign = (await client.get(STATE, headers=headers(second))).json()
    assert foreign["current"]["order_id"] == other.id
    assert foreign["next"] is None and foreign["offer"] is None
    assert foreign["position_status"] == "missing" and not foreign["has_contact"]
    assert (
        await client.post(CLOSE, headers=headers(token), json={"shift_no": 1})
    ).json()["shift_state"] == "closing"
    remaining = (await client.get(STATE, headers=headers(token))).json()
    assert remaining["current"] == own["current"] and remaining["offer"] is None
