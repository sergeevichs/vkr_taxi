"""М08–М13. Условия, восстановление ответа и права пассажира."""

from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.db.commands import Command, IdempotencyRecord
from app.geo.catalog import get_catalog
from app.geo.osrm import RoutingError, RoutingFailure
from app.notifications.models import OutboxEvent
from app.orders.models import Order, OrderEvent, TripQuote
from tests.auth_helpers import check_error, headers
from tests.factories import add_on_shift, add_order, add_user
from tests.order_helpers import (
    ACTIVE,
    ORDERS,
    QUOTES,
    cancel,
    confirm,
    passenger,
    places,
    quote,
)

pytestmark = pytest.mark.usefixtures("demo_auth", "clock", "roads")


@pytest.fixture
async def token(client, test_session_factory):
    return await passenger(client, test_session_factory)


async def test_m08_to_cancel_and_recover(
    client, token, session, clock, roads, test_session_factory
):
    async with session.begin():
        driver, vehicle, _, _ = await add_on_shift(session, 3)
    assert (await client.get(ACTIVE, headers=headers(token))).json()["order"] is None
    data = await quote(client, token)
    assert set(data) == {
        "quote_id",
        "pickup",
        "dropoff",
        "route_geometry",
        "distance_m",
        "duration_s",
        "price_rub",
        "tariff_version",
        "pickup_eta_s",
        "availability",
        "expires_at",
        "server_time",
    }
    assert data["price_rub"] == 191 and data["tariff_version"] == "1"
    assert data["availability"] == "available" and data["pickup_eta_s"] == 120
    assert data["expires_at"] == "2026-01-01T00:02:00Z"
    assert data["pickup"]["id"] == "sobornaya-13b"
    assert data["route_geometry"]["coordinates"][1] == [41.8, 55.2]  # объезд вне зоны
    async with session.begin():
        assert await session.scalar(select(Order)) is None
    other = await passenger(client, test_session_factory, 2)
    key = str(uuid4())
    check_error(
        await confirm(client, other, data["quote_id"], key=key), 404, "not_found"
    )
    response = await confirm(client, token, data["quote_id"], key=key)
    assert response.status_code == 201
    receipt = response.json()
    oid = receipt["order_id"]
    assert receipt == {"order_id": oid, "version": 1, "status": "searching"}
    async with session.begin():
        order = await session.get(Order, oid)
        assert order.candidate_queue is None and order.round_no == 1
        assert order.last_position == 0 and order.routing_retries == 0
        event = (await session.scalars(select(OrderEvent))).one()
        signal = (await session.scalars(select(OutboxEvent))).one()
        saved = (await session.scalars(select(IdempotencyRecord))).one()
        assert event.event_type == "created" and event.sequence == order.version == 1
        assert (
            signal.payload["event_id"] == event.id
            and signal.recipient_id == order.passenger_id
        )
        assert saved.response_status == 201 and saved.response_body == receipt
    active = (await client.get(ACTIVE, headers=headers(token))).json()
    detail = f"{ORDERS}/{oid}"
    assert (await client.get(detail, headers=headers(token))).json() == active["order"]
    assert active["order"]["assignment"] is None and active["order"][
        "allowed_actions"
    ] == ["cancel"]
    assert active["order"]["server_time"] == active["server_time"]
    assert "id" not in active["order"]["pickup"]
    assert active["order"]["route_geometry"] == data["route_geometry"]
    check_error(await client.get(detail, headers=headers(other)), 404, "not_found")
    check_error(await cancel(client, other, oid), 404, "not_found")
    check_error(
        await confirm(client, token, data["quote_id"] + 2, key=key),
        409,
        "idempotency_conflict",
    )
    cancel_key = str(uuid4())
    stopped = await cancel(client, token, oid, key=cancel_key)
    assert stopped.status_code == 200 and stopped.json() == {
        "order_id": oid,
        "version": 2,
        "status": "cancelled",
    }
    assert (await cancel(client, token, oid, key=cancel_key)).json() == stopped.json()
    check_error(await cancel(client, token, oid), 409, "transition_forbidden")
    assert (await client.get(ACTIVE, headers=headers(token))).json()["order"] is None
    clock.now += timedelta(seconds=121)
    roads.duration.reset_mock()
    replay = await confirm(client, token, data["quote_id"], key=key)
    assert replay.status_code == 201 and replay.json() == receipt
    used = await confirm(client, token, data["quote_id"])
    check_error(used, 409, "quote_already_used")
    assert used.json()["error"]["details"] == {"order_id": oid}
    roads.duration.assert_not_awaited()
    final = (await client.get(detail, headers=headers(token))).json()
    assert final["status"] == "cancelled" and final["allowed_actions"] == []
    assert final["finish_reason"] == "passenger_cancelled"
    assert (await client.get(ORDERS, headers=headers(other))).json()["items"] == []
    history = (await client.get(ORDERS, headers=headers(token))).json()
    assert history["items"][0]["finish_reason"] == "passenger_cancelled"
    assert "route_geometry" not in history["items"][0]


@pytest.mark.parametrize(
    "changes,code",
    [
        ({"catalog_version": "old"}, "catalog_changed"),
        ({"pickup_id": "bad"}, "place_unknown"),
        ({"dropoff_id": "sobornaya-13b"}, "same_place"),
        ({"pickup_lat": 55}, "invalid_input"),
        ({"passenger_id": 42}, "invalid_input"),
        ({"price_rub": 10}, "invalid_input"),
        ({"dropoff_id": 12}, "invalid_input"),
        ({"catalog_version": ""}, "invalid_input"),
    ],
)
async def test_bad_pair_before_routing(client, token, roads, changes, code):
    response = await client.post(QUOTES, headers=headers(token), json=places(**changes))
    check_error(response, 409 if code == "catalog_changed" else 422, code)
    roads.trip.assert_not_awaited()


@pytest.mark.parametrize(
    "failure,code,status",
    [
        (RoutingFailure.NO_ROUTE, "route_not_found", 422),
        (RoutingFailure.NO_SEGMENT, "point_not_routable", 422),
        (RoutingFailure.UNAVAILABLE, "routing_unavailable", 503),
        (RoutingFailure.INVALID, "routing_unavailable", 503),
    ],
)
async def test_trip_route_failure(client, token, session, roads, failure, code, status):
    roads.trip.side_effect = RoutingError(failure)
    response = await client.post(QUOTES, headers=headers(token), json=places())
    check_error(response, status, code)
    assert await session.scalar(select(TripQuote)) is None


@pytest.mark.parametrize(
    "eta,expected",
    [
        (0, "available"),
        (1799.9, "available"),
        (1800, "no_driver"),
        (RoutingFailure.NO_ROUTE, "no_driver"),
        (RoutingFailure.UNAVAILABLE, "routing_unavailable"),
        (None, "no_driver"),
    ],
)
async def test_availability(client, token, session, roads, eta, expected):
    if eta is not None:
        async with session.begin():
            await add_on_shift(session, 3)
    if isinstance(eta, RoutingFailure):
        roads.duration.side_effect = RoutingError(eta)
    else:
        roads.duration.return_value = eta
    data = await quote(client, token)
    assert data["price_rub"] == 191 and data["availability"] == expected
    qid = data["quote_id"]
    if expected == "available":
        assert data["pickup_eta_s"] == eta
        assert (await confirm(client, token, qid)).status_code == 201
    else:
        assert data["pickup_eta_s"] is None
        async with session.begin():
            await add_on_shift(session, 4)
        roads.duration.reset_mock(side_effect=True)
        check_error(await confirm(client, token, qid), 409, "quote_not_confirmable")
        roads.duration.assert_not_awaited()


async def test_group_partial_and_repeat_failure(client, token, session, roads):
    async with session.begin():
        await add_on_shift(session, 3)
        await add_on_shift(session, 4)
    data = await quote(client, token)
    roads.duration.side_effect = [10, RoutingError(RoutingFailure.UNAVAILABLE)] * 2
    partial = await quote(client, token)
    assert (
        partial["availability"] == "routing_unavailable"
        and partial["pickup_eta_s"] is None
    )
    assert partial["price_rub"] == data["price_rub"]
    check_error(
        await confirm(client, token, data["quote_id"]), 503, "routing_unavailable"
    )
    assert await session.scalar(select(Order)) is None
    assert await session.scalar(select(IdempotencyRecord)) is None


async def test_expiry_tampering_and_lost_availability(
    client, token, session, roads, clock
):
    async with session.begin():
        driver, _, _, _ = await add_on_shift(session, 3)
    qid = (await quote(client, token))["quote_id"]
    for fields in (
        {"price_rub": 1},
        {"role": "dispatcher"},
        {"pickup_id": "x"},
        {"driver_id": 1},
        {"passenger_id": 3},
    ):
        check_error(await confirm(client, token, qid, **fields), 422, "invalid_input")
    for value in (0, -1, True, "1", 99999999999):
        check_error(await confirm(client, token, value), 422, "invalid_input")
    check_error(
        await client.post(
            ORDERS, headers={"Authorization": "Bearer " + token}, json={"quote_id": qid}
        ),
        422,
        "invalid_input",
    )
    async with session.begin():
        driver.accepts_offers = False
    check_error(await confirm(client, token, qid), 409, "no_driver")
    clock.now += timedelta(seconds=120)
    check_error(await confirm(client, token, qid), 409, "quote_expired")
    assert await session.scalar(select(Order)) is None


async def test_snapshot_and_catalog_version(client, token, session, roads, monkeypatch):
    from app.orders import pricing

    async with session.begin():
        await add_on_shift(session, 3)
    old = await quote(client, token)
    catalog = get_catalog()
    monkeypatch.setattr(catalog, "version", "new")
    monkeypatch.delitem(catalog.places, "sobornaya-13b")
    monkeypatch.setattr(pricing, "RATE_RUB_PER_KM", 500)
    response = await client.post(
        QUOTES, headers=headers(token), json=places(catalog_version="old")
    )
    check_error(response, 409, "catalog_changed")
    created = await confirm(client, token, old["quote_id"])
    assert created.status_code == 201
    order = (await client.get(ACTIVE, headers=headers(token))).json()["order"]
    assert (
        order["price_rub"] == 191 and order["route_geometry"] == old["route_geometry"]
    )
    assert order["pickup"]["display_address"] == old["pickup"]["display_address"]
    assert roads.trip.await_count == 1


async def test_rollback_after_outbox(client, token, session, monkeypatch):
    async with session.begin():
        await add_on_shift(session, 3)
    qid = (await quote(client, token))["quote_id"]

    def crash(*args, **kwargs):
        raise RuntimeError("перед записью результата")

    with monkeypatch.context() as patch:
        patch.setattr(Command, "save", crash)
        with pytest.raises(RuntimeError, match="перед записью"):
            await confirm(client, token, qid)
    async with session.begin():
        for model in (Order, OrderEvent, OutboxEvent, IdempotencyRecord):
            assert await session.scalar(select(func.count()).select_from(model)) == 0
    assert (await confirm(client, token, qid)).status_code == 201


async def test_history_tied_dates_and_bad_cursor(client, token, session):
    user_id = (await client.get("/api/v1/me", headers=headers(token))).json()["id"]
    async with session.begin():
        other = await add_user(session, 3)
        items = []
        for i in range(5):
            item = await add_order(
                session,
                user_id,
                ("completed", "cancelled", "interrupted", "unfulfilled")[i % 4],
            )
            items.append(item.id)
            await add_order(session, other.id, "completed")
    seen = []
    params = {"limit": 2}
    for size in (2, 2, 1):
        reply = await client.get(ORDERS, headers=headers(token), params=params)
        assert reply.status_code == 200
        page = reply.json()
        assert len(page["items"]) == size
        seen.extend(x["order_id"] for x in page["items"])
        params["cursor"] = page["next_cursor"]
    assert seen == items[::-1] and params["cursor"] is None
    for bad in (
        {"limit": 0},
        {"limit": 51},
        {"cursor": ""},
        {"cursor": "foo"},
        {"cursor": "1234.99"},
        {"passenger_id": user_id},
        [("limit", 1), ("limit", 2)],
    ):
        check_error(
            await client.get(ORDERS, params=bad, headers=headers(token)),
            422,
            "invalid_input",
        )


async def test_number_recovery_with_new_active_order(client, token, session, roads):
    async with session.begin():
        await add_on_shift(session, 3)
    key = str(uuid4())
    first = await quote(client, token)
    second = await quote(client, token)
    created = await confirm(client, token, first["quote_id"], key=key)
    oid = created.json()["order_id"]
    check_error(
        await confirm(client, token, second["quote_id"]), 409, "active_order_exists"
    )
    await cancel(client, token, oid)
    current = (await confirm(client, token, second["quote_id"])).json()["order_id"]
    roads.duration.reset_mock()
    replay = await confirm(client, token, first["quote_id"], key=key)
    assert replay.json() == created.json()
    assert (await client.get(f"{ORDERS}/{oid}", headers=headers(token))).json()[
        "status"
    ] == "cancelled"
    active = (await client.get(ACTIVE, headers=headers(token))).json()
    assert active["order"]["order_id"] == current != oid
    roads.duration.assert_not_awaited()


async def test_personal_uuids_and_active_ownership(
    client, token, session, test_session_factory
):
    other = await passenger(client, test_session_factory, 2)
    async with session.begin():
        await add_on_shift(session, 3)
    key = str(uuid4())
    orders = []
    for access in (token, other):
        qid = (await quote(client, access))["quote_id"]
        response = await confirm(client, access, qid, key=key)
        assert response.status_code == 201
        orders.append(response.json()["order_id"])
    assert orders[0] != orders[1]
    check_error(
        await client.get(f"{ORDERS}/{orders[1]}", headers=headers(token)),
        404,
        "not_found",
    )


async def test_openapi_and_orders_without_access(client):
    from app.main import app

    schema = app.openapi()
    for path, method, status in (
        (QUOTES, "post", "201"),
        (ORDERS, "post", "201"),
        (ORDERS, "get", "200"),
        (ACTIVE, "get", "200"),
        (ORDERS + "/{order_id}", "get", "200"),
        (ORDERS + "/{order_id}/cancel", "post", "200"),
    ):
        operation = schema["paths"][path][method]
        assert operation["security"] and status in operation["responses"]
        assert "422" in operation["responses"]
        kwargs = {"json": places()} if path == QUOTES else {}
        check_error(
            await client.request(method, path.replace("{order_id}", "1"), **kwargs),
            401,
            "session_invalid",
        )
