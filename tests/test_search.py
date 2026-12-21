"""S10, G06–G09. Состояние очереди между независимыми вызовами."""

from datetime import timedelta

import pytest
from sqlalchemy import select

from app.dispatch.models import DriverOffer
from app.dispatch.search import Step
from app.geo.osrm import RoutingError, RoutingFailure
from app.orders.models import Order, OrderEvent
from tests.auth_helpers import headers
from tests.dispatch_helpers import respond, sent, state, step
from tests.driver_helpers import AVAILABILITY, CLOSE
from tests.factories import add_on_shift
from tests.order_helpers import cancel, register

pytestmark = pytest.mark.usefixtures("demo_auth", "clock", "roads")


async def test_search_only_once_and_last_offer_before_exhaustion(
    client, test_session_factory, crew, roads, clock
):
    factory = test_session_factory
    oid, offer = await sent(client, factory, roads, crew)
    assert await step(factory, oid, roads) == Step.WAITING
    async with factory() as s:
        search = await s.get(Order, oid)
        assert search.candidate_queue == [
            {"driver_id": crew.driver_id, "vehicle_id": crew.vehicle_id}
        ]
        assert (
            search.last_position == 1 and search.version == 2 and search.round_no == 1
        )
    clock.now += timedelta(seconds=10)
    assert await step(factory, oid, roads) == Step.WAITING
    clock.now += timedelta(seconds=8)
    assert await step(factory, oid, roads) == Step.EXPIRED
    assert await step(factory, oid, roads) == Step.UNFULFILLED
    assert await step(factory, oid, roads) == Step.INACTIVE
    async with factory() as s:
        record = await s.get(DriverOffer, offer)
        order = await s.get(Order, oid)
        assert record.outcome == "expired" and record.closed_at == clock.now
        assert record.expires_at == clock.now - timedelta(seconds=3)
        assert order.status == "unfulfilled" and order.round_no == 1
        assert order.last_position == 1 and order.version == 4
        assert list(
            await s.scalars(select(OrderEvent.event_type).order_by(OrderEvent.sequence))
        ) == ["created", "offer_sent", "offer_expired", "unfulfilled"]


@pytest.mark.parametrize("reason", ["closed", "time", "no_path", "empty"])
async def test_skip_never_creates_a_refusal(
    client, test_session_factory, crew, roads, reason
):
    factory = test_session_factory
    oid = await register(client, crew.first)
    if reason == "empty":
        await client.post(CLOSE, headers=headers(crew.driver), json={"shift_no": 1})
    assert await step(factory, oid, roads) == Step.BUILT
    if reason == "closed":
        await client.put(
            AVAILABILITY,
            headers=headers(crew.driver),
            json={"shift_no": 1, "accepts_offers": False},
        )
    if reason == "time":
        roads.duration.return_value = 1800
    if reason == "no_path":
        roads.duration.side_effect = RoutingError(RoutingFailure.NO_ROUTE)
    if reason != "empty":
        assert await step(factory, oid, roads) == Step.SKIPPED
    assert await step(factory, oid, roads) == Step.UNFULFILLED
    async with factory() as s:
        assert await s.scalar(select(DriverOffer)) is None
        order = await s.get(Order, oid)
        assert order.last_position == int(reason != "empty") and order.version == 2


@pytest.mark.parametrize("stage", ["initial", "second"])
@pytest.mark.parametrize(
    "failure", [RoutingFailure.INVALID, RoutingFailure.UNAVAILABLE]
)
async def test_routing_retries_and_evidence(
    client, test_session_factory, crew, roads, clock, stage, failure
):
    factory = test_session_factory
    if stage == "second":
        async with factory.begin() as s:
            await add_on_shift(s, 4)
        oid, offer = await sent(client, factory, roads, crew)
        response = await respond(client, crew.driver, offer, "decline")
        assert response.status_code == 200
    else:
        oid = await register(client, crew.first)
    roads.duration.side_effect = RoutingError(failure)
    if failure == RoutingFailure.UNAVAILABLE:
        for i, pause in enumerate([2, 5]):
            assert await step(factory, oid, roads) == Step.PAUSED
            async with factory() as s:
                order = await s.get(Order, oid)
                assert (
                    order.routing_retries == i
                    and order.retry_at == clock.now + timedelta(seconds=pause)
                )
                assert (order.candidate_queue is None) == (stage == "initial")
            assert await step(factory, oid, roads) == Step.WAITING
            clock.now += timedelta(seconds=pause)
    assert await step(factory, oid, roads) == Step.REVIEW
    assert await step(factory, oid, roads) == Step.WAITING
    async with factory() as s:
        order = await s.get(Order, oid)
        assert (
            order.status == "searching"
            and order.dispatcher_reason == "routing_error"
            and order.retry_at is None
        )
        evidence = await s.scalar(
            select(OrderEvent.evidence).where(
                OrderEvent.event_type == "review_requested"
            )
        )
        assert evidence == {
            "round_no": 1,
            "last_position": int(stage == "second"),
            "routing_retries": 2 if failure == RoutingFailure.UNAVAILABLE else 0,
        }
    assert (await cancel(client, crew.first, oid)).status_code == 200
    assert await step(factory, oid, roads) == Step.INACTIVE


async def test_foreign_expired_offer_closed_before_new_one(
    client, test_session_factory, crew, roads, clock
):
    factory = test_session_factory
    second = await register(client, crew.second)
    assert await step(factory, second, roads) == Step.BUILT
    first, offer = await sent(client, factory, roads, crew)
    clock.now += timedelta(seconds=15)
    assert await step(factory, second, roads) == Step.EXPIRED
    async with factory() as s:
        assert (await s.get(Order, second)).last_position == 0
        assert (await s.get(DriverOffer, offer)).outcome == "expired"
    assert await step(factory, second, roads) == Step.OFFERED
    assert (await state(client, crew.driver))["offer"]["order_id"] == second


@pytest.mark.parametrize(
    "queue, cursor",
    [
        (None, 1),
        ([], 1),
        ({"driver_id": 1, "vehicle_id": 2}, 0),
        ([{"driver_id": 1}], 0),
        ([{"driver_id": True, "vehicle_id": 2}], 0),
        ([{"driver_id": 1, "vehicle_id": 2}, {"driver_id": 1, "vehicle_id": 3}], 1),
    ],
)
async def test_invalid_queue_stops_without_false_outcome(
    session, roads, caplog, queue, cursor
):
    from app.dispatch.search import search_step
    from tests.factories import add_order, add_user

    async with session.begin():
        passenger = await add_user(session, 1)
        order = await add_order(session, passenger.id)
        order.candidate_queue = queue
        order.last_position = cursor
    assert await search_step(session, order.id, roads) == Step.INACTIVE
    assert "Нарушена структура очереди" in caplog.text
    assert order.status == "searching" and order.version == 1
    assert order.last_position == cursor and order.candidate_queue == queue
    assert await session.scalar(select(DriverOffer)) is None
    roads.duration.assert_not_awaited()
