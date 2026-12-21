"""Сервис Д11. Доступ, актуальность, доказательства и связанные поездки S13."""

from datetime import timedelta
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from app.core.errors import ServiceError
from app.dispatch.models import DriverOffer
from app.dispatch.search import Step
from app.dispatcher.resolution import Resolution, resolve_order
from app.dispatcher.reviews import ReviewQuery, Serviceability, apply_decision
from app.drivers.models import Vehicle
from app.geo.osrm import RoutingError, RoutingFailure
from app.notifications.models import OutboxEvent
from app.orders.models import Assignment, Order, OrderEvent
from tests.auth_helpers import check_error, headers
from tests.dispatch_helpers import (
    accepted,
    arrive,
    complete,
    drive,
    locate,
    respond,
    sent,
    state,
    step,
    underway,
)
from tests.driver_helpers import AVAILABILITY, HEARTBEAT
from tests.factories import add_on_shift
from tests.order_helpers import ACTIVE, cancel, register

pytestmark = pytest.mark.usefixtures("demo_auth", "clock", "roads")


async def resolve(
    factory, crew, oid, version, decision, job=None, *, key=None, **changes
):
    data = Resolution(
        expected_version=version,
        decision=decision,
        reason="Проверено по обращению",
        assignment_id=job,
        **changes,
    )
    async with factory() as s:
        return await resolve_order(s, crew.dispatcher, key or uuid4(), oid, data)


@pytest.mark.parametrize(
    "data",
    [
        {"decision": "confirm_arrival"},
        {"decision": "confirm_breakdown", "assignment_id": 11},
        {
            "decision": "confirm_unavailable",
            "assignment_id": 11,
            "expected_next_assignment_id": None,
        },
        {
            "decision": "confirm_unavailable",
            "assignment_id": 11,
            "expected_last_seen_at": None,
        },
        {"decision": "resume_search", "assignment_id": 11},
        {"decision": "confirm_no_show", "assignment_id": 11, "reason": "  "},
        {"decision": "change_status", "assignment_id": 11},
    ],
)
def test_conditional_fields(data):
    with pytest.raises(ValidationError):
        Resolution.model_validate({"reason": "Проверка", "expected_version": 1, **data})


@pytest.mark.parametrize("bad", ["stale", "inaccurate", "far"])
async def test_arrival_review_and_no_show(
    client, test_session_factory, crew, roads, clock, bad
):
    factory = test_session_factory
    oid, job = await accepted(client, factory, roads, crew)
    if bad == "stale":
        clock.now += timedelta(seconds=31)
    elif bad == "inaccurate":
        await locate(client, crew.driver, clock, accuracy=80)
    else:
        await locate(client, crew.driver, clock, "sovetskaya-134")
    for _ in range(2):
        report = await drive(client, crew.driver, job, "arrive")
        assert report.json() == {
            "order_id": oid,
            "version": 4,
            "status": "en_route",
            "result": "review_requested",
        }
    await locate(client, crew.driver, clock)
    after = await state(client, crew.driver)
    assert after["current"]["allowed_actions"] == ["breakdown"]
    assert after["current"]["dispatcher_reason"] == "arrival_check"
    async with factory() as s:
        event = (
            await s.scalars(
                select(OrderEvent).where(OrderEvent.event_type == "review_requested")
            )
        ).one()
        assert set(event.evidence) == {
            "measured_at",
            "received_at",
            "accuracy_m",
            "usable",
            "distance_to_pickup_m",
            "last_seen_at",
        }
        assert event.evidence["usable"] == (bad == "far")
        if bad == "far":
            assert event.evidence["distance_to_pickup_m"] > 200
        if bad == "inaccurate":
            assert event.evidence["accuracy_m"] == 80
    with pytest.raises(ServiceError, match="stale_decision"):
        await resolve(factory, crew, oid, 4, "confirm_no_show", job)
    clock.now += timedelta(seconds=15)
    key = uuid4()
    decision = await resolve(factory, crew, oid, 4, "confirm_arrival", job, key=key)
    assert decision == await resolve(
        factory, crew, oid, 4, "confirm_arrival", job, key=key
    )
    with pytest.raises(ServiceError, match="stale_decision"):
        await resolve(factory, crew, oid, 4, "confirm_arrival", job)
    current = (await state(client, crew.driver))["current"]
    assert current["arrived_at"] == clock.now.isoformat().replace("+00:00", "Z")
    clock.now += timedelta(seconds=299)
    check_error(await drive(client, crew.driver, job, "no-show"), 409, "too_early")
    clock.now += timedelta(seconds=1)
    for _ in range(2):
        report = await drive(client, crew.driver, job, "no-show")
        assert (
            report.json()["result"] == "review_requested"
            and report.json()["version"] == 6
        )
    check_error(
        await drive(
            client, crew.driver, job, "start", body={"destination_confirmed": True}
        ),
        409,
        "transition_forbidden",
    )
    await resolve(factory, crew, oid, 6, "confirm_no_show", job)
    async with factory() as s:
        row = await s.get(Order, oid)
        assert (
            row.status == "cancelled"
            and row.finish_reason == "no_show"
            and row.version == 7
        )
        assert row.dispatcher_reason is None


async def test_reject_arrival_then_breakdown_priority(
    client, test_session_factory, crew, roads, clock
):
    factory = test_session_factory
    oid, job = await accepted(client, factory, roads, crew)
    await locate(client, crew.driver, clock, accuracy=80)
    await drive(client, crew.driver, job, "arrive")
    await resolve(factory, crew, oid, 4, "reject_report", job)
    assert (await drive(client, crew.driver, job, "arrive")).json()["version"] == 6
    for _ in range(2):
        broken = await drive(
            client,
            crew.driver,
            job,
            "breakdown",
            body={"comment": "  Нужна проверка  "},
        )
        assert broken.json()["version"] == 7
    check_error(
        await drive(client, crew.driver, job, "arrive"), 409, "transition_forbidden"
    )
    with pytest.raises(ServiceError, match="invalid_input"):
        await resolve(factory, crew, oid, 7, "reject_report", job)
    await resolve(
        factory, crew, oid, 7, "reject_report", job, expected_next_assignment_id=None
    )
    driver = await state(client, crew.driver)
    assert (
        not driver["accepts_offers"] and driver["current"]["dispatcher_reason"] is None
    )
    async with factory() as s:
        vehicle = await s.get(Vehicle, crew.vehicle_id)
        assert vehicle.is_serviceable and vehicle.service_version == 3
        assert (
            await s.scalar(select(OrderEvent.reason).where(OrderEvent.sequence == 7))
            == "Нужна проверка"
        )
        assert (
            await s.scalar(select(OrderEvent.reason).where(OrderEvent.sequence == 8))
            == "Проверено по обращению"
        )
    await locate(client, crew.driver, clock)
    await arrive(client, crew, job)


@pytest.mark.parametrize("round_no", [1, 3])
@pytest.mark.parametrize("stage", ["en_route", "arrived", "waiting"])
async def test_breakdown_and_round_limit(
    client, test_session_factory, crew, roads, clock, round_no, stage
):
    factory = test_session_factory
    if stage == "waiting":
        first, job = await underway(client, factory, roads, crew)
        target, following = await accepted(client, factory, roads, crew, crew.second)
    else:
        first, job = await accepted(client, factory, roads, crew)
        target, following = first, None
        if stage == "arrived":
            await arrive(client, crew, job)
    if round_no == 3:
        async with factory.begin() as s:
            (await s.get(Order, target)).round_no = 3
            offer = await s.scalar(
                select(DriverOffer).where(DriverOffer.order_id == target)
            )
            offer.round_no = 3
    report = await drive(
        client, crew.driver, job, "breakdown", body={"comment": "Учебная неисправность"}
    )
    assert report.json()["result"] == "review_requested"
    version = report.json()["version"]
    driver = await state(client, crew.driver)
    assert not driver["accepts_offers"] and driver["current"]["allowed_actions"] == []
    key = uuid4()
    decision = await resolve(
        factory,
        crew,
        first,
        version,
        "confirm_breakdown",
        job,
        expected_next_assignment_id=following,
        key=key,
    )
    assert decision == await resolve(
        factory,
        crew,
        first,
        version,
        "confirm_breakdown",
        job,
        expected_next_assignment_id=following,
        key=key,
    )
    async with factory() as s:
        if following:
            assert (await s.get(Order, first)).status == "interrupted"
            assert (await s.get(Assignment, following)).end_reason == "breakdown"
        assert (await s.get(Assignment, job)).end_reason == "breakdown"
        assert not (await s.get(Vehicle, crew.vehicle_id)).is_serviceable
        order = await s.get(Order, target)
        assert order.status == ("searching" if round_no == 1 else "unfulfilled")
        assert order.round_no == (2 if round_no == 1 else 3)
        assert order.dispatcher_reason is None and order.retry_at is None
        if round_no == 1:
            assert (
                order.candidate_queue is None
                and order.last_position == 0
                and order.routing_retries == 0
            )
        if following:
            passenger_ids = {
                o.id: o.passenger_id for o in await s.scalars(select(Order))
            }
            for event in await s.scalars(
                select(OutboxEvent).where(
                    OutboxEvent.recipient_id.in_(passenger_ids.values())
                )
            ):
                assert event.recipient_id == passenger_ids[event.order_id]
                assert event.order_id == event.payload["order_id"]
    assert (await state(client, crew.driver))["shift_state"] == "closed"
    check_error(
        await drive(client, crew.driver, job, "arrive"), 409, "assignment_inactive"
    )
    if round_no == 1:
        async with factory.begin() as s:
            await add_on_shift(s, 4)
        assert await step(factory, target, roads) == Step.BUILT
        assert await step(factory, target, roads) == Step.OFFERED
        assert (
            await client.get(
                ACTIVE, headers=headers(crew.second if following else crew.first)
            )
        ).json()["order"]["assignment"] is None


async def test_next_cancel_invalidates_breakdown_form(
    client, test_session_factory, crew, roads
):
    factory = test_session_factory
    first, job = await underway(client, factory, roads, crew)
    b, following = await accepted(client, factory, roads, crew, crew.second)
    report = await drive(client, crew.driver, job, "breakdown", body={})
    version = report.json()["version"]
    assert (await cancel(client, crew.second, b)).status_code == 200
    for action in ("confirm_breakdown", "reject_report"):
        with pytest.raises(ServiceError, match="stale_decision"):
            await resolve(
                factory,
                crew,
                first,
                version,
                action,
                job,
                expected_next_assignment_id=following,
            )
    await resolve(
        factory,
        crew,
        first,
        version,
        "confirm_breakdown",
        job,
        expected_next_assignment_id=None,
    )
    async with factory() as s:
        assert (await s.get(Order, b)).status == "cancelled"


async def test_cancel_before_breakdown_resolution(
    client, test_session_factory, crew, roads
):
    factory = test_session_factory
    oid, job = await accepted(client, factory, roads, crew)
    await drive(client, crew.driver, job, "breakdown", body={})
    assert (await cancel(client, crew.first, oid)).status_code == 200
    with pytest.raises(ServiceError, match="stale_decision"):
        await resolve(
            factory,
            crew,
            oid,
            4,
            "confirm_breakdown",
            job,
            expected_next_assignment_id=None,
        )
    assert (await state(client, crew.driver))["shift_state"] == "closed"
    async with factory() as s:
        assert not (await s.get(Vehicle, crew.vehicle_id)).is_serviceable


async def test_confirm_unavailable_rechecks_contact(
    client, test_session_factory, crew, roads, clock
):
    factory = test_session_factory
    a, job = await underway(client, factory, roads, crew)
    b, next_id = await accepted(client, factory, roads, crew, crew.second)
    seen = clock.now

    async def confirm(stamp):
        return await resolve(
            factory,
            crew,
            a,
            5,
            "confirm_unavailable",
            job,
            expected_next_assignment_id=next_id,
            expected_last_seen_at=stamp,
        )

    clock.now += timedelta(seconds=30)
    with pytest.raises(ServiceError, match="stale_decision"):
        await confirm(seen)
    clock.now += timedelta(seconds=1)
    assert (await state(client, crew.driver))["current"]["dispatcher_reason"] is None
    assert (
        await client.post(HEARTBEAT, headers=headers(crew.driver), json={"shift_no": 1})
    ).status_code == 204
    restored = clock.now
    with pytest.raises(ServiceError, match="stale_decision"):
        await confirm(seen)
    clock.now += timedelta(seconds=31)
    with pytest.raises(ServiceError, match="stale_decision"):
        await confirm(seen)
    await confirm(restored)
    async with factory() as s:
        assert (await s.get(Order, a)).status == "interrupted"
        assert (await s.get(Order, b)).round_no == 2
        assert (await s.get(Vehicle, crew.vehicle_id)).is_serviceable
    assert (await state(client, crew.driver))["shift_state"] == "closed"


async def test_routing_resume_and_old_key(client, test_session_factory, crew, roads):
    factory = test_session_factory
    oid = await register(client, crew.first)
    roads.duration.side_effect = RoutingError(RoutingFailure.INVALID)
    assert await step(factory, oid, roads) == Step.REVIEW
    key = uuid4()
    decision = await resolve(factory, crew, oid, 2, "resume_search", key=key)
    assert await step(factory, oid, roads) == Step.REVIEW
    assert await resolve(factory, crew, oid, 2, "resume_search", key=key) == decision
    with pytest.raises(ServiceError, match="stale_decision"):
        await resolve(factory, crew, oid, 2, "resume_search")
    await cancel(client, crew.first, oid)
    with pytest.raises(ServiceError, match="stale_decision"):
        await resolve(factory, crew, oid, 4, "resume_search")


async def test_breakdown_revokes_unanswered_offer(
    client, test_session_factory, crew, roads
):
    factory = test_session_factory
    a, current = await underway(client, factory, roads, crew)
    b, offer = await sent(client, factory, roads, crew, crew.second)
    report = await drive(client, crew.driver, current, "breakdown", body={})
    assert report.json()["version"] == 6
    check_error(await respond(client, crew.driver, offer), 409, "offer_closed")
    assert await step(factory, b, roads) == Step.UNFULFILLED
    async with factory() as s:
        assert (await s.get(DriverOffer, offer)).outcome == "revoked"
        assert (await s.get(Order, a)).status == "in_trip"
        assert (await s.get(Order, b)).round_no == 1
        assert (
            await s.scalars(
                select(OrderEvent.event_type)
                .where(OrderEvent.order_id == b)
                .order_by(OrderEvent.sequence)
            )
        ).all() == ["created", "offer_sent", "offer_revoked", "unfulfilled"]


async def test_dismiss_breakdown_with_two_trips(
    client, test_session_factory, crew, roads
):
    factory = test_session_factory
    a, current = await underway(client, factory, roads, crew)
    b, following = await accepted(client, factory, roads, crew, crew.second)
    await drive(
        client, crew.driver, current, "breakdown", body={"comment": "Для диспетчера"}
    )
    for token, oid in ((crew.first, a), (crew.second, b)):
        result = await client.get(ACTIVE, headers=headers(token))
        passenger = result.json()["order"]
        assert (
            passenger["order_id"] == oid
            and passenger["dispatcher_reason"] == "breakdown"
        )
        assert passenger["assignment"]["pickup_eta_s"] is None
        assert passenger["assignment"]["eta_updated_at"] is None
        assert "Для диспетчера" not in result.text
    with pytest.raises(ServiceError, match="stale_decision"):
        await resolve(
            factory,
            crew,
            b,
            4,
            "confirm_breakdown",
            following,
            expected_next_assignment_id=None,
        )
    await resolve(
        factory,
        crew,
        a,
        6,
        "reject_report",
        current,
        expected_next_assignment_id=following,
    )
    driver = await state(client, crew.driver)
    assert (
        driver["current"]["dispatcher_reason"]
        is driver["next"]["dispatcher_reason"]
        is None
    )
    assert not driver["accepts_offers"] and driver["current"]["allowed_actions"] == [
        "complete",
        "breakdown",
    ]
    assert (await complete(client, crew, current)).json()["version"] == 8
    promoted = (await state(client, crew.driver))["current"]
    assert (
        promoted["order_id"] == b
        and promoted["assignment_id"] == following
        and promoted["version"] == 6
    )


async def test_cancel_promoted_during_breakdown_and_repair(
    client, test_session_factory, crew, roads
):
    factory = test_session_factory
    _, current = await underway(client, factory, roads, crew)
    b, following = await accepted(client, factory, roads, crew, crew.second)
    await complete(client, crew, current)
    report = await drive(client, crew.driver, following, "breakdown", body={})
    version = report.json()["version"]
    enabled = {"shift_no": 1, "accepts_offers": True}
    check_error(
        await client.put(AVAILABILITY, headers=headers(crew.driver), json=enabled),
        409,
        "vehicle_unavailable",
    )
    assert (await cancel(client, crew.second, b)).json()["status"] == "cancelled"
    with pytest.raises(ServiceError, match="stale_decision"):
        await resolve(
            factory,
            crew,
            b,
            version,
            "confirm_breakdown",
            following,
            expected_next_assignment_id=None,
        )
    check_error(
        await client.put(AVAILABILITY, headers=headers(crew.driver), json=enabled),
        409,
        "shift_conflict",
    )
    async with factory() as s:
        car = await s.get(Vehicle, crew.vehicle_id)
        assert not car.is_serviceable and car.service_version == 2
    async with factory() as s:
        await apply_decision(
            s,
            crew.dispatcher,
            uuid4(),
            ReviewQuery(kind="vehicle"),
            crew.vehicle_id,
            Serviceability(is_serviceable=True, expected_service_version=2),
        )
    async with factory() as s:
        assert (await s.get(Vehicle, crew.vehicle_id)).is_serviceable
        order = await s.get(Order, b)
        assert order.status == "cancelled" and order.version == version + 1
        assert (await s.get(Assignment, following)).end_reason == "passenger_cancelled"


async def test_second_position_resume_and_dispatcher_access(
    client, test_session_factory, crew, roads, clock
):
    factory = test_session_factory
    async with factory.begin() as s:
        await add_on_shift(s, 4)
    oid, first = await sent(client, factory, roads, crew)
    assert (await respond(client, crew.driver, first, "decline")).status_code == 200
    roads.duration.side_effect = RoutingError(RoutingFailure.UNAVAILABLE)
    for wait in (2, 5):
        assert await step(factory, oid, roads) == Step.PAUSED
        clock.now += timedelta(seconds=wait)
    assert await step(factory, oid, roads) == Step.REVIEW
    data = Resolution(
        expected_version=4, decision="resume_search", reason="Связь восстановлена"
    )
    key = uuid4()
    async with factory() as s:
        with pytest.raises(ServiceError, match="session_invalid"):
            await resolve_order(s, crew.driver, key, oid, data)
        await resolve_order(s, crew.dispatcher, key, oid, data)
        with pytest.raises(ServiceError, match="session_invalid"):
            await resolve_order(s, crew.driver, key, oid, data)
    async with factory() as s:
        order = await s.get(Order, oid)
        assert order.last_position == 1 and order.round_no == 1 and order.version == 5
        assert (
            order.dispatcher_reason is order.retry_at is None
            and not order.routing_retries
        )
    roads.duration.side_effect = None
    assert await step(factory, oid, roads) == Step.OFFERED
    async with factory() as s:
        next_offer = (
            await s.scalars(select(DriverOffer).where(DriverOffer.outcome == "pending"))
        ).one()
        assert (
            next_offer.order_id == oid
            and next_offer.position == 2
            and next_offer.driver_id != crew.driver_id
        )
