"""T06-02, T06-03, T07-07. Личный вход → допуск → смена → первая точка."""

from uuid import uuid4

import pytest

from app.core.config import settings
from app.core.errors import ServiceError
from app.dispatcher.reviews import ReviewQuery, Serviceability, apply_decision
from app.drivers.models import DriverProfile, Vehicle
from tests.auth_helpers import API, check_error, dispatcher_login, headers
from tests.driver_helpers import (
    AVAILABILITY,
    CAR,
    CLOSE,
    OPEN,
    PICK,
    POSITION,
    STATE,
    VEHICLES,
    decide,
    opening,
    point,
    ready_driver,
)
from tests.factories import add_order

pytestmark = pytest.mark.usefixtures("demo_auth")


async def test_login_to_usable_position_and_replay(client, test_session_factory, clock):
    factory = test_session_factory
    dispatcher = await dispatcher_login(factory)
    token, driver_id, car = await ready_driver(client, factory, dispatcher)
    initial = (await client.get(STATE, headers=headers(token))).json()
    assert initial["shift_no"] == 0 and initial["shift_state"] == "closed"
    assert initial["selected_vehicle_id"] == car
    assert not initial["can_send_position"] and not initial["can_claim_position"]
    command = headers(token)
    request = opening(car)
    response = await client.post(OPEN, headers=command, json=request)
    expected = {
        "shift_no": 1,
        "shift_state": "open",
        "selected_vehicle_id": car,
        "accepts_offers": False,
    }
    assert response.status_code == 200 and response.json() == expected
    check_error(
        await client.post(OPEN, headers=command, json=opening(car, 1)),
        409,
        "idempotency_conflict",
    )
    check_error(
        await client.post(OPEN, headers=headers(token), json=request),
        409,
        "shift_conflict",
    )
    check_error(
        await client.post(f"{API}/me/deactivate", headers=headers(token)),
        409,
        "shift_conflict",
    )
    availability = headers(token)
    enabled = {"shift_no": 1, "accepts_offers": True}
    assert (
        await client.put(AVAILABILITY, headers=availability, json=enabled)
    ).json() == enabled
    state = (await client.get(STATE, headers=command)).json()
    assert state["position_status"] == "missing" and not state["has_contact"]
    assert state["accepts_offers"] and state["can_send_position"]
    assert not state["can_claim_position"] and state["last_message_no"] is None
    sent = await client.put(POSITION, headers=command, json=point(clock.now))
    assert sent.json() == {
        "accepted": True,
        "last_message_no": 1,
        "server_time": "2026-01-01T00:00:00Z",
    }
    state = (await client.get(STATE, headers=command)).json()
    assert state["has_contact"] and state["position_status"] == "usable"
    assert "position_session_id" not in state
    for field in ("current", "next", "offer"):
        assert state[field] is None
    async with factory() as session:
        with pytest.raises(ServiceError, match="vehicle_unavailable"):
            await apply_decision(
                session,
                dispatcher,
                uuid4(),
                ReviewQuery(kind="vehicle"),
                car,
                Serviceability(is_serviceable=False, expected_service_version=1),
            )
        profile = await session.get(DriverProfile, driver_id)
        assert (
            profile.shift_opened_at == clock.now
            and profile.position_session_id is not None
        )
    close = headers(token)
    assert (await client.post(CLOSE, headers=close, json={"shift_no": 1})).json() == {
        "shift_no": 1,
        "shift_state": "closed",
    }
    assert (await client.post(OPEN, headers=command, json=request)).json() == expected
    assert (
        await client.put(AVAILABILITY, headers=availability, json=enabled)
    ).json() == enabled
    state = (await client.get(STATE, headers=command)).json()
    assert (
        state["shift_state"] == "closed"
        and state["shift_no"] == 1
        and not state["accepts_offers"]
    )
    assert not state["has_contact"] and state["position_status"] == "missing"
    assert state["position_source"] is None and state["last_message_no"] is None
    check_error(
        await client.post(OPEN, headers=headers(token), json=request),
        409,
        "shift_conflict",
    )
    opened = await client.post(OPEN, headers=headers(token), json=opening(car, 1))
    assert opened.json()["shift_no"] == 2
    assert (await client.post(CLOSE, headers=close, json={"shift_no": 1})).json()[
        "shift_state"
    ] == "closed"
    check_error(
        await client.post(CLOSE, headers=headers(token), json={"shift_no": 1}),
        409,
        "shift_conflict",
    )
    check_error(
        await client.put(AVAILABILITY, headers=headers(token), json=enabled),
        409,
        "shift_conflict",
    )
    assert (await client.get(STATE, headers=command)).json()["shift_state"] == "open"


async def test_changed_selection_and_two_vehicles(client, test_session_factory):
    factory = test_session_factory
    dispatcher = await dispatcher_login(factory)
    token, driver_id, first = await ready_driver(client, factory, dispatcher)
    old = (await client.get(STATE, headers=headers(token))).json()
    other = await client.post(
        VEHICLES, headers=headers(token), json={**CAR, "plate": "X002KY162"}
    )
    second = other.json()["vehicle_id"]
    assert other.json()["plate"] == "Х002КУ162"
    check_error(
        await client.put(PICK, headers=headers(token), json={"vehicle_id": second}),
        409,
        "vehicle_unavailable",
    )
    await decide(factory, dispatcher, "vehicle", second)
    selected = headers(token)
    assert (
        await client.put(PICK, headers=selected, json={"vehicle_id": second})
    ).status_code == 200
    check_error(
        await client.put(PICK, headers=selected, json={"vehicle_id": first}),
        409,
        "idempotency_conflict",
    )
    check_error(
        await client.post(
            OPEN, headers=headers(token), json=opening(old["selected_vehicle_id"])
        ),
        409,
        "shift_conflict",
    )
    assert (await client.get(STATE, headers=headers(token))).json()[
        "shift_state"
    ] == "closed"
    assert (
        await client.post(OPEN, headers=headers(token), json=opening(second))
    ).status_code == 200
    check_error(
        await client.put(PICK, headers=headers(token), json={"vehicle_id": first}),
        409,
        "shift_conflict",
    )
    async with factory() as session:
        await apply_decision(
            session,
            dispatcher,
            uuid4(),
            ReviewQuery(kind="vehicle"),
            first,
            Serviceability(is_serviceable=False, expected_service_version=1),
        )
        assert not (await session.get(Vehicle, first)).is_serviceable
        assert (
            await session.get(DriverProfile, driver_id)
        ).selected_vehicle_id == second


async def test_passenger_obligation_and_deactivation(client, test_session_factory):
    factory = test_session_factory
    dispatcher = await dispatcher_login(factory)
    token, driver, car = await ready_driver(client, factory, dispatcher)
    async with factory.begin() as session:
        profile = await session.get(DriverProfile, driver)
        await add_order(session, profile.user_id)
    check_error(
        await client.post(OPEN, headers=headers(token), json=opening(car)),
        409,
        "active_order_exists",
    )
    check_error(
        await client.post(f"{API}/me/deactivate", headers=headers(token)),
        409,
        "active_order_exists",
    )
    state = (await client.get(STATE, headers=headers(token))).json()
    assert state["shift_state"] == "closed" and state["shift_no"] == 0


async def test_simulator_is_opt_in(client, test_session_factory, monkeypatch, clock):
    dispatcher = await dispatcher_login(test_session_factory)
    token, driver, car = await ready_driver(client, test_session_factory, dispatcher)
    assert settings.__class__.model_fields["demo_simulator"].default is False
    monkeypatch.setattr(settings, "demo_simulator", False)
    command = headers(token)
    data = opening(car, source="simulator")
    check_error(
        await client.post(OPEN, headers=command, json=data), 403, "role_forbidden"
    )
    monkeypatch.setattr(settings, "demo_simulator", True)
    assert (await client.post(OPEN, headers=command, json=data)).status_code == 200
    check_error(
        await client.put(POSITION, headers=command, json=point(clock.now)),
        409,
        "shift_conflict",
    )
    assert (
        await client.put(
            POSITION, headers=command, json=point(clock.now, source="simulator")
        )
    ).json()["accepted"]
    assert (await client.get(STATE, headers=command)).json()[
        "position_source"
    ] == "simulator"


async def test_vehicle_breaks_before_open_and_rejected_car_is_locked_during_shift(
    client, test_session_factory
):
    factory = test_session_factory
    dispatcher = await dispatcher_login(factory)
    token, _, car = await ready_driver(client, factory, dispatcher)
    added = await client.post(
        VEHICLES, headers=headers(token), json={**CAR, "plate": "B007MC62"}
    )
    second = added.json()["vehicle_id"]
    await decide(factory, dispatcher, "vehicle", second, reason="Исправить сведения")
    async with factory() as session:
        query = ReviewQuery(kind="vehicle")
        await apply_decision(
            session,
            dispatcher,
            uuid4(),
            query,
            car,
            Serviceability(is_serviceable=False, expected_service_version=1),
        )
        check_error(
            await client.post(OPEN, headers=headers(token), json=opening(car)),
            409,
            "vehicle_unavailable",
        )
        await apply_decision(
            session,
            dispatcher,
            uuid4(),
            query,
            car,
            Serviceability(is_serviceable=True, expected_service_version=2),
        )
    assert (
        await client.post(OPEN, headers=headers(token), json=opening(car))
    ).status_code == 200
    path = f"{VEHICLES}/{second}/resubmit"
    data = {**CAR, "plate": "В007МС62"}
    check_error(
        await client.post(path, headers=headers(token), json=data),
        409,
        "shift_conflict",
    )
    assert (
        await client.post(CLOSE, headers=headers(token), json={"shift_no": 1})
    ).status_code == 200
    assert (await client.post(path, headers=headers(token), json=data)).json()[
        "submission_no"
    ] == 2
