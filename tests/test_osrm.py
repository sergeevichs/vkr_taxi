"""G09, T08-05. Состояние дороги отдельно от ошибок запроса и сервиса."""

import asyncio

import httpx
import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.geo.osrm import Osrm, RoutingError, RoutingFailure, open_router

START = (41.39001, 54.93234)
END = (41.3777, 54.923)
LINE = {"type": "LineString", "coordinates": [START, END]}
TRIP = {"geometry": LINE, "duration": 123.4, "distance": 1111.0}


async def test_direction_trip_duration_and_zero():
    def handle(request):
        assert request.method == "GET" and request.url.host == "osrm"
        params = request.url.params
        assert params["steps"] == "false"
        if params["overview"] == "full":
            assert (
                request.url.path == "/route/v1/driving/41.39001,54.93234;41.3777,54.923"
            )
            assert params["geometries"] == "geojson"
            route = TRIP
        else:
            assert params["overview"] == "false"
            assert (
                request.url.path == "/route/v1/driving/41.3777,54.923;41.39001,54.93234"
            )
            route = {"duration": 0}
        return httpx.Response(200, json={"code": "Ok", "routes": [route]})

    async with httpx.AsyncClient(
        base_url="http://osrm:5000", transport=httpx.MockTransport(handle)
    ) as client:
        router = Osrm(client)
        trip = await router.trip(START, END)
        assert trip.geometry.coordinates == [START, END]
        assert trip.distance == 1111 and trip.duration == 123.4
        assert await router.duration(END, START) == 0


@pytest.mark.parametrize(
    "status,body,expected",
    [
        (400, {"code": "NoRoute"}, RoutingFailure.NO_ROUTE),
        (400, {"code": "NoSegment"}, RoutingFailure.NO_SEGMENT),
        (503, {"code": "NoRoute"}, RoutingFailure.UNAVAILABLE),
        (502, "bad gateway", RoutingFailure.UNAVAILABLE),
        (400, {"code": "InvalidQuery"}, RoutingFailure.INVALID),
        (404, {"code": "InvalidService"}, RoutingFailure.INVALID),
        (307, "", RoutingFailure.INVALID),
        (200, "<!DOCTYPE html>", RoutingFailure.INVALID),
        (200, [], RoutingFailure.INVALID),
        (200, {}, RoutingFailure.INVALID),
        (200, {"code": "Ok", "routes": []}, RoutingFailure.INVALID),
        (200, {"code": "Ok", "routes": [None]}, RoutingFailure.INVALID),
        (200, {"code": "Ok", "routes": [{}]}, RoutingFailure.INVALID),
        (200, {"code": "Ok", "routes": [{"duration": -10}]}, RoutingFailure.INVALID),
        (200, '{"code":"Ok","routes":[{"duration":1e999}]}', RoutingFailure.INVALID),
        (200, '{"code":"Ok","routes":[{"duration":NaN}]}', RoutingFailure.INVALID),
        (200, {"code": "Ok", "routes": [{"duration": True}]}, RoutingFailure.INVALID),
        (200, {"code": "Ok", "routes": [{"duration": "15"}]}, RoutingFailure.INVALID),
    ],
)
async def test_routing_errors(status, body, expected):
    def handle(request):
        if isinstance(body, str):
            return httpx.Response(status, text=body)
        return httpx.Response(status, json=body)

    async with httpx.AsyncClient(
        base_url="http://osrm:5000", transport=httpx.MockTransport(handle)
    ) as client:
        for method in (Osrm(client).duration, Osrm(client).trip):
            with pytest.raises(RoutingError) as raised:
                await method(START, END)
            assert raised.value.failure == expected


@pytest.mark.parametrize(
    "change",
    [
        {"geometry": None},
        {"distance": None},
        {"distance": -1},
        {"distance": "50"},
        {"geometry": {"type": "LineString", "coordinates": [START]}},
        {"geometry": {"type": "Polygon", "coordinates": [START, END]}},
        {"geometry": {"type": "LineString", "coordinates": [START, [41, 91]]}},
        {"geometry": {"type": "LineString", "coordinates": [[181, 0], END]}},
        {"geometry": {"type": "LineString", "coordinates": [[True, 0], END]}},
    ],
)
async def test_corrupt_trip(change):
    def handle(request):
        return httpx.Response(200, json={"code": "Ok", "routes": [{**TRIP, **change}]})

    async with httpx.AsyncClient(
        base_url="http://osrm:5000", transport=httpx.MockTransport(handle)
    ) as client:
        with pytest.raises(RoutingError) as raised:
            await Osrm(client).trip(START, END)
        assert raised.value.failure == RoutingFailure.INVALID


@pytest.mark.parametrize(
    "failure", [httpx.ConnectError, httpx.ReadTimeout, TimeoutError]
)
async def test_transport_failure(failure):
    def handle(request):
        raise failure("mock")

    async with httpx.AsyncClient(
        base_url="http://osrm:5000", transport=httpx.MockTransport(handle)
    ) as client:
        with pytest.raises(RoutingError) as raised:
            await Osrm(client).duration(START, END)
        assert raised.value.failure == RoutingFailure.UNAVAILABLE


async def test_timeout_covers_the_entire_request(monkeypatch):
    from app.geo import osrm

    monkeypatch.setattr(osrm, "OSRM_TIMEOUT_S", 0.02)

    async def hang(request):
        await asyncio.sleep(5)
        raise AssertionError("истёк срок")

    async with httpx.AsyncClient(
        base_url="http://osrm:5000", transport=httpx.MockTransport(hang)
    ) as client:
        with pytest.raises(RoutingError) as raised:
            await asyncio.wait_for(Osrm(client).duration(START, END), 1)
        assert raised.value.failure == RoutingFailure.UNAVAILABLE


async def test_local_service_and_client_lifespan():
    for url in (
        "https://example.org",
        "http://router.project-osrm.org",
        "http://example.org/osrm",
    ):
        with pytest.raises(ValidationError):
            Settings(osrm_url=url)
    async with open_router() as router:
        assert not router.client.is_closed
        assert not router.client.follow_redirects
        assert router.client.timeout.read == 2
    assert router.client.is_closed
