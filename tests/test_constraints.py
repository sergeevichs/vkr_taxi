"""T14-01, G02, G05, G06, G10. Ограничения проверяем на схеме после Alembic."""

from contextlib import asynccontextmanager
from datetime import timedelta
from decimal import Decimal
from itertools import product

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.dispatch.models import DriverOffer
from app.drivers.models import DriverPosition, DriverProfile, Vehicle
from app.notifications.models import OutboxEvent
from app.orders.models import Assignment, Order, OrderEvent, TripQuote
from app.orders.rules import AssignmentKind, OrderStatus, order_links_match
from tests.factories import (
    MOMENT,
    add_assignment,
    add_driver,
    add_offer,
    add_order,
    add_user,
    add_vehicle,
)


@asynccontextmanager
async def rejected(session: AsyncSession, constraint: str):
    with pytest.raises(IntegrityError) as error:
        async with session.begin_nested():
            yield
            await session.flush()
    assert error.value.orig.__cause__.constraint_name == constraint


async def test_partial_unique_indexes_v04(session: AsyncSession) -> None:
    result = await session.execute(
        text("""
        SELECT c.relname, t.relname, pg_get_expr(i.indpred, i.indrelid),
               ARRAY(SELECT pg_get_indexdef(c.oid, n, true)
                     FROM generate_series(1, i.indnkeyatts) AS n)
        FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid
        JOIN pg_class t ON t.oid = i.indrelid
        WHERE i.indisunique AND i.indpred IS NOT NULL AND i.indisvalid
          AND t.relnamespace = current_schema()::regnamespace
    """)
    )
    indexes = {name: (table, pred, keys) for name, table, pred, keys in result}
    assert {name: (table, keys) for name, (table, _, keys) in indexes.items()} == {
        "uq_orders_active_passenger": ("orders", ["passenger_id"]),
        "uq_driver_offers_pending_order": ("driver_offers", ["order_id"]),
        "uq_driver_offers_pending_driver": ("driver_offers", ["driver_id"]),
        "uq_assignments_active_order": ("assignments", ["order_id"]),
        "uq_assignments_active_driver_kind": ("assignments", ["driver_id", "kind"]),
        "uq_assignments_active_vehicle_kind": ("assignments", ["vehicle_id", "kind"]),
    }

    # Выполняем именно выражения из каталога PostgreSQL на независимом наборе V04.
    states = [
        "searching",
        "waiting",
        "en_route",
        "arrived",
        "in_trip",
        "completed",
        "cancelled",
        "unfulfilled",
        "interrupted",
    ]
    outcomes = ["pending", "accepted", "declined", "expired", "revoked"]
    included = {}
    for name, (table, predicate, _) in indexes.items():
        if table == "orders":
            flags = await session.scalars(
                text(
                    f"SELECT {predicate} FROM unnest(CAST(:values AS text[])) AS status"
                ),
                {"values": states},
            )
            included[name] = dict(zip(states, flags, strict=True))
        elif table == "driver_offers":
            flags = await session.scalars(
                text(
                    f"SELECT {predicate} FROM unnest(CAST(:values AS text[])) AS outcome"
                ),
                {"values": outcomes},
            )
            included[name] = dict(zip(outcomes, flags, strict=True))
        else:
            flags = await session.scalars(
                text(
                    f"SELECT {predicate} FROM (VALUES (NULL::timestamptz), (now())) AS t(ended_at)"
                )
            )
            included[name] = dict(zip([True, False], flags, strict=True))

    def collision(table, left, right, shared):
        return any(
            included[name][left] and included[name][right] and set(keys) <= shared
            for name, (owner, _, keys) in indexes.items()
            if table == owner
        )

    orders = {
        (a, b)
        for a, b in product(states, repeat=2)
        if collision("orders", a, b, {"passenger_id"})
    }
    assert orders == set(product(states[:5], repeat=2))

    def shared_fields(columns, mask):
        return {key for key, bit in zip(columns, mask, strict=True) if bit == "1"}

    offers = {
        (a, b, mask)
        for a, b, mask in product(outcomes, outcomes, ["00", "01", "10", "11"])
        if collision(
            "driver_offers", a, b, shared_fields(("order_id", "driver_id"), mask)
        )
    }
    assert offers == {("pending", "pending", mask) for mask in ("01", "10", "11")}

    # Маска: один заказ, водитель, машина, вид. Совпадение машины при разных
    # владельцах проверяем логически — фактической вставке помешает FK.
    columns = ("order_id", "driver_id", "vehicle_id", "kind")
    assignments = {
        (a, b, mask)
        for a, b, mask in product(
            [True, False], [True, False], [f"{i:04b}" for i in range(16)]
        )
        if collision("assignments", a, b, shared_fields(columns, mask))
    }
    forbidden = {
        "0011",
        "0101",
        "0111",
        "1000",
        "1001",
        "1010",
        "1011",
        "1100",
        "1101",
        "1110",
        "1111",
    }
    assert assignments == {(True, True, mask) for mask in forbidden}


def test_order_and_links_v04() -> None:
    valid = {
        ("searching", False, None),
        ("searching", True, None),
        ("waiting", False, "next"),
        ("en_route", False, "current"),
        ("arrived", False, "current"),
        ("in_trip", False, "current"),
        ("completed", False, None),
        ("cancelled", False, None),
        ("unfulfilled", False, None),
        ("interrupted", False, None),
    }
    for status, pending, kind in product(
        OrderStatus, [False, True], [None, *AssignmentKind]
    ):
        assert order_links_match(status, pending_offer=pending, assignment=kind) == (
            (status, pending, kind) in valid
        )


async def test_reviews_shift_and_position_constraints(session: AsyncSession) -> None:
    driver, car = await add_driver(session, 1)
    _, foreign = await add_driver(session, 2)
    assert driver.shift_no == 0 and driver.shift_state == "closed"
    assert car.service_version == 1 and car.is_serviceable
    for changes, constraint in [
        (
            {"selected_vehicle_id": foreign.id},
            "fk_driver_profiles_selected_vehicle_id_id_vehicles",
        ),
        ({"shift_state": "open"}, "ck_driver_profiles_shift"),
        ({"accepts_offers": True}, "ck_driver_profiles_accepts_offers"),
        ({"review_status": "approved"}, "ck_driver_profiles_review"),
        ({"reviewed_at": MOMENT}, "ck_driver_profiles_review"),
        ({"submission_no": 0}, "ck_driver_profiles_submission_no"),
    ]:
        async with rejected(session, constraint):
            await session.execute(
                update(DriverProfile)
                .where(DriverProfile.id == driver.id)
                .values(**changes)
                .execution_options(synchronize_session=False)
            )
    driver.selected_vehicle_id = car.id
    await session.flush()
    async with rejected(session, "ck_vehicles_review"):
        await session.execute(
            update(Vehicle)
            .where(Vehicle.id == car.id)
            .values(
                review_status="rejected",
                reviewed_at=MOMENT,
                reviewed_by=driver.user_id,
                rejection_reason="  ",
            )
            .execution_options(synchronize_session=False)
        )
    for accuracy in ("-1", "Infinity", "NaN"):
        async with rejected(session, "ck_driver_positions_accuracy_m"):
            session.add(
                DriverPosition(
                    driver_id=driver.id,
                    shift_no=1,
                    source="device",
                    message_no=1,
                    latitude=55,
                    longitude=41,
                    accuracy_m=Decimal(accuracy),
                    measured_at=MOMENT,
                    received_at=MOMENT,
                )
            )


async def test_quote_owner_and_order_consistency(session: AsyncSession) -> None:
    passenger = await add_user(session, 1)
    other = await add_user(session, 2)
    order = await add_order(session, passenger.id)
    assert order.version == order.round_no == 1
    assert order.candidate_queue is None
    async with rejected(session, "uq_orders_active_passenger"):
        await add_order(session, passenger.id, "in_trip")
    for changes, constraint in [
        ({"passenger_id": other.id}, "fk_orders_quote_id_passenger_id_trip_quotes"),
        ({"round_no": 4}, "ck_orders_round_no"),
        ({"version": 0}, "ck_orders_version"),
        ({"status": "in_trip"}, "ck_orders_trip"),
        ({"finish_reason": "cancelled"}, "ck_orders_finish"),
        ({"status": "cancelled", "finished_at": MOMENT}, "ck_orders_finish"),
        ({"trip_started_at": MOMENT}, "ck_orders_trip"),
    ]:
        async with rejected(session, constraint):
            await session.execute(
                update(Order)
                .where(Order.id == order.id)
                .values(**changes)
                .execution_options(synchronize_session=False)
            )
    async with rejected(session, "ck_trip_quotes_expires"):
        await session.execute(
            update(TripQuote)
            .where(TripQuote.id == order.quote_id)
            .values(expires_at=MOMENT)
        )
    finished = await add_order(session, passenger.id, "completed")
    async with rejected(session, "uq_orders_quote_id"):
        await session.execute(
            update(Order).where(Order.id == finished.id).values(quote_id=order.quote_id)
        )


async def test_offer_uniqueness_and_ownership(session: AsyncSession) -> None:
    driver, car = await add_driver(session, 1)
    _, other = await add_driver(session, 2)
    a = await add_order(session, (await add_user(session, 3)).id)
    b = await add_order(session, (await add_user(session, 4)).id)
    first = await add_offer(session, a.id, car)
    async with rejected(session, "uq_driver_offers_pending_order"):
        await add_offer(session, a.id, other, position=2)
    async with rejected(session, "uq_driver_offers_pending_driver"):
        await add_offer(session, b.id, car)
    for changes, constraint in [
        ({"vehicle_id": other.id}, "fk_driver_offers_vehicle_id_driver_id_vehicles"),
        ({"outcome": "accepted"}, "ck_driver_offers_closed"),
        ({"closed_at": MOMENT}, "ck_driver_offers_closed"),
        ({"expires_at": MOMENT}, "ck_driver_offers_expires"),
    ]:
        async with rejected(session, constraint):
            await session.execute(
                update(DriverOffer)
                .where(DriverOffer.id == first.id)
                .values(**changes)
                .execution_options(synchronize_session=False)
            )
    first.outcome = "declined"
    first.closed_at = MOMENT
    await session.flush()
    await add_offer(session, a.id, other, position=2)
    await add_offer(session, b.id, car)
    assert first.driver_id == driver.id


async def test_assignment_integrity(session: AsyncSession) -> None:
    driver, car = await add_driver(session, 1)
    spare = await add_vehicle(session, driver, 3)
    _, other = await add_driver(session, 2)
    a = await add_order(session, (await add_user(session, 4)).id, "in_trip")
    b = await add_order(session, (await add_user(session, 5)).id, "waiting")
    offer = await add_offer(session, a.id, car, outcome="accepted")
    first = await add_assignment(session, offer)
    alt = await add_offer(session, a.id, other, outcome="accepted", round_no=2)
    async with rejected(session, "uq_assignments_active_order"):
        await add_assignment(session, alt)
    next_offer = await add_offer(session, b.id, car, outcome="accepted")
    spare_offer = await add_offer(session, b.id, spare, outcome="accepted", round_no=2)
    async with rejected(session, "uq_assignments_active_driver_kind"):
        await add_assignment(session, spare_offer)
    for changes, constraint in [
        (
            {"vehicle_id": spare.id},
            "fk_assignments_accepted_offer_id_order_id_driver_id_veh_dcbb",
        ),
        (
            {"order_id": b.id},
            "fk_assignments_accepted_offer_id_order_id_driver_id_veh_dcbb",
        ),
        ({"initial_eta_s": 0}, "ck_assignments_initial_eta_pair"),
        ({"eta_updated_at": MOMENT}, "ck_assignments_latest_eta_pair"),
        ({"current_since": None}, "ck_assignments_current"),
        ({"ended_at": MOMENT}, "ck_assignments_end"),
        ({"arrived_at": MOMENT - timedelta(seconds=1)}, "ck_assignments_current"),
    ]:
        async with rejected(session, constraint):
            await session.execute(
                update(Assignment)
                .where(Assignment.id == first.id)
                .values(**changes)
                .execution_options(synchronize_session=False)
            )
    second = await add_assignment(session, next_offer, "next")
    async with rejected(session, "ck_assignments_current"):
        await session.execute(
            update(Assignment)
            .where(Assignment.id == second.id)
            .values(arrived_at=MOMENT)
        )
    first.ended_at, first.end_reason = MOMENT, "completed"
    await session.flush()
    async with rejected(session, "uq_assignments_accepted_offer_id"):
        await add_assignment(session, offer)
    second.kind, second.current_since = "current", MOMENT
    await session.flush()
    assert await session.scalar(select(func.count()).select_from(Assignment)) == 2


async def test_history_and_outbox_references(session: AsyncSession) -> None:
    _, car = await add_driver(session, 1)
    passenger = await add_user(session, 2)
    a = await add_order(session, passenger.id)
    b = await add_order(session, (await add_user(session, 3)).id)
    offer = await add_offer(session, b.id, car, outcome="accepted")
    job = await add_assignment(session, offer)
    session.add(
        OrderEvent(
            order_id=a.id,
            sequence=1,
            event_type="created",
            occurred_at=MOMENT,
            to_status="searching",
        )
    )
    await session.flush()
    for changes, constraint in [
        ({"offer_id": offer.id}, "fk_order_events_offer_id_order_id_driver_offers"),
        (
            {"assignment_id": job.id},
            "fk_order_events_assignment_id_order_id_assignments",
        ),
    ]:
        async with rejected(session, constraint):
            session.add(
                OrderEvent(
                    order_id=a.id,
                    sequence=2,
                    event_type="assigned",
                    occurred_at=MOMENT,
                    from_status="searching",
                    to_status="en_route",
                    **changes,
                )
            )
    args = dict(order_id=a.id, recipient_id=passenger.id, payload={})
    async with rejected(session, "fk_outbox_events_order_id_sequence_order_events"):
        session.add(OutboxEvent(**args, sequence=2))
    session.add(OutboxEvent(**args, sequence=1))
    await session.flush()
    async with rejected(session, "uq_outbox_events_order_id_sequence_recipient_id"):
        session.add(OutboxEvent(**args, sequence=1))
