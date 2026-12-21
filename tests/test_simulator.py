"""Модельная траектория и штатный контур М20, М23–М25 на тестовом стенде."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from app.core.config import settings
from app.geo.movement import along_route
from app.geo.osrm import RoadTrip, RoutingError, RoutingFailure
from app.geo.schemas import LineString
from scripts.simulator import Driver, Movement, SimulationError
from tests.auth_helpers import dispatcher_login
from tests.driver_helpers import ready_driver
from tests.order_helpers import coords

# Контрольная ломаная с поворотом и остановкой в одной и той же точке.
LINE = LineString(type="LineString", coordinates=[(0, 0), (0, 0), (1, 0), (1, 3)])


@pytest.mark.parametrize(
    ("elapsed", "expected"),
    [
        (-1, (0, 0)),
        (0, (0, 0)),
        (5, (0.5, 0)),
        (10, (1, 0)),
        (25, (1, 1.5)),
        (40, (1, 3)),
        (45, (1, 3)),
    ],
)
def test_position_follows_segments_not_chord(elapsed, expected):
    assert along_route(LINE, elapsed, 40) == pytest.approx(expected)


def test_zero_duration_and_bad_clock():
    assert along_route(LINE, 0, 0) == (1, 3)
    for duration in (-1, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            along_route(LINE, 0, duration)


async def test_movement_uses_only_current_job():
    start = (0, 0)
    movement = Movement(start, speed=2)
    point = SimpleNamespace(coordinates=(1, 3))
    job = SimpleNamespace(
        assignment_id=502,
        status="en_route",
        dispatcher_reason=None,
        pickup=SimpleNamespace(point=point),
    )
    state = SimpleNamespace(current=None, next=job)
    roads = AsyncMock()
    roads.trip.return_value = RoadTrip(distance=450000, duration=40, geometry=LINE)
    assert await movement.sample(state, roads, 1) == start
    roads.trip.assert_not_called()
    state.current = job
    assert await movement.sample(state, roads, 3) == start
    assert await movement.sample(state, roads, 8) == pytest.approx((1, 0))
    assert not movement.at_destination
    assert await movement.sample(state, roads, 23) == (1, 3)
    assert movement.at_destination
    roads.trip.assert_awaited_once_with(start, (1, 3))
    job.status = "arrived"
    assert await movement.sample(state, roads, 40) == (1, 3)
    assert not movement.at_destination
    job.status = "in_trip"
    job.distance_m = 450000
    job.duration_s = 80
    job.route_geometry = LineString(
        type="LineString", coordinates=LINE.coordinates[::-1]
    )
    assert await movement.sample(state, roads, 45) == (1, 3)
    assert await movement.sample(state, roads, 75) == pytest.approx((1, 0))
    job.dispatcher_reason = "breakdown"
    assert await movement.sample(state, roads, 78) == pytest.approx((1, 0))
    assert await movement.sample(state, roads, 110) == pytest.approx((1, 0))
    job.dispatcher_reason = None
    assert await movement.sample(state, roads, 110) == pytest.approx((0.7, 0))
    state.current = None
    assert await movement.sample(state, roads, 135) == pytest.approx((0.7, 0))
    assert roads.trip.await_count == 1


async def test_route_failure_does_not_invent_point_or_reuse_previous_road():
    movement = Movement(coords(), speed=1)
    job = SimpleNamespace(
        assignment_id=37,
        status="en_route",
        dispatcher_reason=None,
        pickup=SimpleNamespace(
            point=SimpleNamespace(coordinates=coords("sovetskaya-134"))
        ),
    )
    roads = AsyncMock()
    roads.trip.side_effect = RoutingError(RoutingFailure.UNAVAILABLE)
    for tick in [5, 10]:
        with pytest.raises(RoutingError):
            await movement.sample(SimpleNamespace(current=job), roads, tick)
    assert movement.point == coords()
    assert roads.trip.await_count == 2


@pytest.mark.usefixtures("demo_auth")
async def test_simulator_uses_standard_commands(
    client, test_session_factory, monkeypatch
):
    dispatcher = await dispatcher_login(test_session_factory)
    user, _, _ = await ready_driver(client, test_session_factory, dispatcher)
    driver = Driver(client)
    driver.tokens = {"access_token": user}
    monkeypatch.setattr(settings, "demo_simulator", False)
    with pytest.raises(SimulationError):
        await driver.open(claim=False)
    assert (await driver.state()).shift_no == 0
    monkeypatch.setattr(settings, "demo_simulator", True)
    assert await driver.open(claim=False) == 1
    state = await driver.state()
    assert not state.accepts_offers
    assert state.position_source == "simulator" and state.can_send_position
    assert not state.has_contact and state.last_message_no is None
    with pytest.raises(SimulationError):
        await driver.open(claim=True)
    with pytest.raises(SimulationError):
        await driver.open(claim=False)
    first = await driver.position(state, coords(), claim=False)
    assert first.accepted and first.last_message_no == 1
    after = await driver.state()
    assert after.has_contact and after.position_status == "usable"
    assert not (await driver.position(state, coords(), claim=False)).accepted
    assert (await driver.position(after, coords(), claim=False)).last_message_no == 2
    await driver.request(
        "POST",
        "/driver/shift/close",
        key="00000000-0000-4000-8000-000000000001",
        shift_no=1,
    )
    assert (await driver.state()).shift_state == "closed"


async def test_dropped_open_keeps_key_and_input():
    requests = []

    def handler(request):
        requests.append(request)
        if len(requests) == 1:
            raise httpx.ReadTimeout("обрыв")
        return httpx.Response(200, json={"shift_no": 1})

    async with httpx.AsyncClient(
        base_url="https://testserver", transport=httpx.MockTransport(handler)
    ) as client:
        await Driver(client).request(
            "POST", "/driver/shift/open", key="command", expected_shift_no=0
        )
    assert len(requests) == 2
    first, second = requests
    assert (
        first.headers["Idempotency-Key"]
        == second.headers["Idempotency-Key"]
        == "command"
    )
    assert first.content == second.content


async def test_lost_connection_during_refresh_can_recover():
    attempts = 0

    def handler(request):
        nonlocal attempts
        if request.url.path == "/api/v1/auth/refresh":
            assert "Authorization" not in request.headers
            attempts += 1
            if attempts == 1:
                raise httpx.ConnectError("Обрыв до отправки")
            return httpx.Response(
                200, json={"access_token": "second", "refresh_token": "next"}
            )
        if request.headers["Authorization"] == "Bearer first":
            return httpx.Response(401)
        assert request.headers["Authorization"] == "Bearer second"
        return httpx.Response(200, json={"shift_no": 5})

    async with httpx.AsyncClient(
        base_url="https://testserver", transport=httpx.MockTransport(handler)
    ) as client:
        driver = Driver(client)
        driver.tokens = {"access_token": "first", "refresh_token": "original"}
        with pytest.raises(httpx.ConnectError):
            await driver.request("GET", "/driver/state")
        assert await driver.request("GET", "/driver/state") == {"shift_no": 5}
    assert attempts == 2
