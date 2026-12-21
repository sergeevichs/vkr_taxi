"""T06-03, T08-06. Позиция, связь и права двух сессий одной учётной записи."""

import json
from datetime import timedelta

import pytest
from pydantic import ValidationError

from app.auth.models import AuthSession
from app.auth.tokens import read_access
from app.drivers.models import DriverPosition, DriverProfile
from app.drivers.schemas import PositionUpdate
from tests.auth_helpers import API, check_error, dispatcher_login, headers, login
from tests.driver_helpers import (
    CLOSE,
    HEARTBEAT,
    OPEN,
    POSITION,
    STATE,
    opening,
    point,
    ready_driver,
)
from tests.factories import MOMENT

pytestmark = pytest.mark.usefixtures("demo_auth")


@pytest.fixture
async def two_devices(client, test_session_factory, clock):
    dispatcher = await dispatcher_login(test_session_factory)
    first, driver, car = await ready_driver(client, test_session_factory, dispatcher)
    clock.now += timedelta(seconds=60)
    second = (await login(client, test_session_factory))["tokens"]["access_token"]
    assert (
        await client.post(OPEN, headers=headers(first), json=opening(car))
    ).status_code == 200
    return first, second, driver, car


@pytest.mark.parametrize(
    "changes",
    [
        {"shift_no": 0},
        {"shift_no": "1"},
        {"shift_no": True},
        {"message_no": 0},
        {"message_no": 2**31},
        {"message_no": 1.1},
        {"message_no": False},
        {"claim_source": 1},
        {"source": "gps"},
        {"latitude": -90.0001},
        {"longitude": 180.0001},
        {"accuracy_m": -1},
        {"accuracy_m": float("inf")},
        {"latitude": float("nan")},
        {"longitude": "41.1"},
        {"latitude": True},
        {"accuracy_m": None},
        {"driver_id": 1},
        {"position_session_id": 1},
        {"measured_at": 0},
        {"measured_at": "2026-01-01T00:00:00+00:00"},
        {"measured_at": "2026-01-01T00:00:00"},
        {"measured_at": "2026-13-01T00:00:00Z"},
    ],
)
def test_bad_input(changes):
    with pytest.raises(ValidationError):
        PositionUpdate.model_validate({**point(MOMENT), **changes})


async def test_order_and_shift_boundaries(
    client, two_devices, clock, test_session_factory
):
    token, _, driver, car = two_devices
    access = {"Authorization": f"Bearer {token}"}
    start = clock.now
    for measured in (
        start - timedelta(microseconds=1),
        start + timedelta(microseconds=1),
    ):
        skipped = await client.put(POSITION, headers=access, json=point(measured))
        assert skipped.json() == {
            "accepted": False,
            "last_message_no": None,
            "server_time": "2026-01-01T00:01:00Z",
        }
    for value in (float("inf"), float("nan")):
        invalid = await client.put(
            POSITION,
            headers={**access, "Content-Type": "application/json"},
            content=json.dumps(point(start, accuracy_m=value)),
        )
        check_error(invalid, 422, "invalid_input")
    assert not (await client.get(STATE, headers=access)).json()["has_contact"]
    clock.now += timedelta(seconds=2)
    first = point(clock.now, latitude=-90, longitude=180, message_no=4, accuracy_m=0)
    assert (await client.put(POSITION, headers=access, json=first)).json()["accepted"]
    clock.now += timedelta(seconds=3)
    for data in (first, point(clock.now, message_no=3), point(start, message_no=8)):
        response = await client.put(POSITION, headers=access, json=data)
        assert (
            not response.json()["accepted"] and response.json()["last_message_no"] == 4
        )
    async with test_session_factory() as session:
        saved = await session.get(DriverPosition, driver)
        profile = await session.get(DriverProfile, driver)
        assert saved.received_at == profile.last_seen_at == start + timedelta(seconds=2)
        assert (saved.latitude, saved.longitude, saved.accuracy_m) == (-90, 180, 0)
    # Пропуск номера и равное время измерения разрешены, новую неточную точку сохраняем.
    second = {**first, "message_no": 11, "accuracy_m": 80}
    assert (await client.put(POSITION, headers=access, json=second)).json()["accepted"]
    state = (await client.get(STATE, headers=access)).json()
    assert state["position_status"] == "inaccurate" and state["has_contact"]
    assert (
        await client.post(CLOSE, headers=headers(token), json={"shift_no": 1})
    ).status_code == 200
    check_error(
        await client.post(HEARTBEAT, headers=access, json={"shift_no": 1}),
        409,
        "shift_conflict",
    )
    assert (
        await client.post(OPEN, headers=headers(token), json=opening(car, 1))
    ).status_code == 200
    state = (await client.get(STATE, headers=access)).json()
    assert (
        state["position_status"] == "missing"
        and state["last_message_no"] is None
        and not state["has_contact"]
    )
    ignored = await client.put(POSITION, headers=access, json=point(start, shift_no=2))
    assert not ignored.json()["accepted"] and ignored.json()["last_message_no"] is None
    assert (
        await client.put(POSITION, headers=access, json=point(clock.now, shift_no=2))
    ).json()["accepted"]
    check_error(
        await client.put(
            POSITION, headers=access, json=point(clock.now, message_no=20)
        ),
        409,
        "shift_conflict",
    )
    check_error(
        await client.post(HEARTBEAT, headers=access, json={"shift_no": 1}),
        409,
        "shift_conflict",
    )
    state = (await client.get(STATE, headers=access)).json()
    assert state["last_message_no"] == 1 and state["position_status"] == "usable"


async def test_contact_and_position_age_are_separate(
    client, two_devices, clock, test_session_factory
):
    first, second, driver, _ = two_devices
    access = headers(first)
    measured = clock.now
    assert (
        await client.put(POSITION, headers=access, json=point(measured, accuracy_m=50))
    ).json()["accepted"]
    clock.now += timedelta(seconds=30)
    state = (await client.get(STATE, headers=access)).json()
    assert state["has_contact"] and state["position_status"] == "usable"
    assert not (await client.get(STATE, headers=headers(second))).json()[
        "can_claim_position"
    ]
    clock.now += timedelta(milliseconds=1)
    state = (await client.get(STATE, headers=access)).json()
    assert not state["has_contact"] and state["position_status"] == "stale"
    assert (await client.get(STATE, headers=headers(second))).json()[
        "can_claim_position"
    ]
    assert (
        await client.post(HEARTBEAT, headers=access, json={"shift_no": 1})
    ).status_code == 204
    state = (await client.get(STATE, headers=access)).json()
    assert state["has_contact"] and state["position_status"] == "stale"
    assert state["last_measured_at"] == "2026-01-01T00:01:00Z"
    assert not (await client.get(STATE, headers=headers(second))).json()[
        "can_claim_position"
    ]
    async with test_session_factory() as session:
        position = await session.get(DriverPosition, driver)
        assert position.received_at == position.measured_at == measured
        assert (await session.get(DriverProfile, driver)).last_seen_at == clock.now
    assert (
        await client.put(
            POSITION,
            headers=access,
            json=point(clock.now, accuracy_m=50.1, message_no=2),
        )
    ).json()["accepted"]
    assert (await client.get(STATE, headers=access)).json()[
        "position_status"
    ] == "inaccurate"
    clock.now += timedelta(seconds=31)
    assert (await client.get(STATE, headers=access)).json()[
        "position_status"
    ] == "stale"


@pytest.mark.parametrize(
    "loss", ["first_contact_timeout", "timeout", "logout", "expiry"]
)
async def test_only_explicit_claim_with_usable_new_point(
    client, two_devices, clock, test_session_factory, loss
):
    first, second, driver, _ = two_devices
    access = headers(first)
    other = headers(second)
    start = clock.now
    if loss != "first_contact_timeout":
        assert (
            await client.put(POSITION, headers=access, json=point(start, message_no=9))
        ).json()["accepted"]
    check_error(
        await client.post(HEARTBEAT, headers=other, json={"shift_no": 1}),
        409,
        "shift_conflict",
    )
    check_error(
        await client.put(
            POSITION, headers=other, json=point(start, message_no=10, claim_source=True)
        ),
        409,
        "shift_conflict",
    )
    if loss == "logout":
        assert (
            await client.post(f"{API}/auth/logout", headers=access)
        ).status_code == 204
    elif loss == "expiry":
        async with test_session_factory.begin() as session:
            auth = await session.get(AuthSession, read_access(first).session_id)
            auth.expires_at = start
    else:
        clock.now += timedelta(seconds=30)
        assert not (await client.get(STATE, headers=other)).json()["can_claim_position"]
        clock.now += timedelta(milliseconds=1)
    state = (await client.get(STATE, headers=other)).json()
    assert state["can_claim_position"] and not state["can_send_position"]
    valid = point(clock.now, message_no=10, claim_source=True)
    for data in ({**valid, "claim_source": False}, {**valid, "source": "simulator"}):
        check_error(
            await client.put(POSITION, headers=other, json=data), 409, "shift_conflict"
        )
    invalid = [{**valid, "accuracy_m": 51}]
    if loss != "first_contact_timeout":
        invalid.append({**valid, "message_no": 9})
    if loss == "timeout":
        invalid.append(point(start, message_no=10, claim_source=True))
    for data in invalid:
        result = await client.put(POSITION, headers=other, json=data)
        assert not result.json()["accepted"]
        assert (await client.get(STATE, headers=other)).json()["can_claim_position"]
    assert (await client.put(POSITION, headers=other, json=valid)).json()["accepted"]
    assert not (await client.put(POSITION, headers=other, json=valid)).json()[
        "accepted"
    ]
    state = (await client.get(STATE, headers=other)).json()
    assert state["can_send_position"] and not state["can_claim_position"]
    assert state["last_message_no"] == 10 and state["has_contact"]
    assert (
        await client.post(HEARTBEAT, headers=other, json={"shift_no": 1})
    ).status_code == 204
    if loss.endswith("timeout"):
        check_error(
            await client.put(
                POSITION, headers=access, json=point(clock.now, message_no=11)
            ),
            409,
            "shift_conflict",
        )
        check_error(
            await client.post(HEARTBEAT, headers=access, json={"shift_no": 1}),
            409,
            "shift_conflict",
        )
    async with test_session_factory() as session:
        assert (
            await session.get(DriverProfile, driver)
        ).position_session_id == read_access(second).session_id


async def test_first_heartbeat_and_slow_but_ordered_point(client, two_devices, clock):
    first, second, _, _ = two_devices
    opened = clock.now
    clock.now += timedelta(seconds=29)
    assert (
        await client.post(HEARTBEAT, headers=headers(first), json={"shift_no": 1})
    ).status_code == 204
    clock.now += timedelta(seconds=2)
    state = (await client.get(STATE, headers=headers(second))).json()
    assert state["has_contact"] and not state["can_claim_position"]
    assert state["position_status"] == "missing" and state["last_message_no"] is None
    data = point(opened, accuracy_m=5)
    assert (await client.put(POSITION, headers=headers(first), json=data)).json()[
        "accepted"
    ]
    state = (await client.get(STATE, headers=headers(first))).json()
    assert state["has_contact"] and state["position_status"] == "stale"
    assert state["last_message_no"] == 1
