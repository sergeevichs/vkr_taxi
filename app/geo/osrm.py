"""Дорожный маршрут и оценка подачи через один локальный OSRM."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from enum import StrEnum
from typing import Annotated

import httpx
from pydantic import BaseModel, Field, StrictFloat

from app.core.config import settings
from app.core.policy import OSRM_TIMEOUT_S
from app.geo.schemas import Coordinates, LineString


class RoutingFailure(StrEnum):
    NO_ROUTE = "NoRoute"
    NO_SEGMENT = "NoSegment"
    UNAVAILABLE = "unavailable"
    INVALID = "invalid_response"


class RoutingError(Exception):
    def __init__(self, failure: RoutingFailure):
        super().__init__(failure)
        self.failure = failure


type Measure = Annotated[StrictFloat, Field(ge=0, allow_inf_nan=False)]


class _Estimate(BaseModel):
    duration: Measure


class RoadTrip(_Estimate):
    distance: Measure
    geometry: LineString


class Osrm:
    def __init__(self, client: httpx.AsyncClient):
        self.client = client

    async def trip(self, start: Coordinates, end: Coordinates) -> RoadTrip:
        return await self._route(start, end, RoadTrip)

    async def duration(self, start: Coordinates, end: Coordinates) -> float:
        return (await self._route(start, end, _Estimate)).duration

    async def _route[T: _Estimate](
        self, start: Coordinates, end: Coordinates, result: type[T]
    ) -> T:
        coords = f"{start[0]},{start[1]};{end[0]},{end[1]}"
        params = {"steps": "false", "skip_waypoints": "true", "overview": "false"}
        if result is RoadTrip:
            params.update(overview="full", geometries="geojson")
        try:
            async with asyncio.timeout(OSRM_TIMEOUT_S):
                response = await self.client.get(
                    f"/route/v1/driving/{coords}", params=params
                )
        except (httpx.RequestError, TimeoutError):
            raise RoutingError(RoutingFailure.UNAVAILABLE) from None

        if response.is_server_error:
            raise RoutingError(RoutingFailure.UNAVAILABLE)
        if response.status_code not in (200, 400):
            raise RoutingError(RoutingFailure.INVALID)
        try:
            data = response.json()
            code = data["code"]
            if code in (RoutingFailure.NO_ROUTE, RoutingFailure.NO_SEGMENT):
                raise RoutingError(RoutingFailure(code))
            if code != "Ok" or response.status_code != 200:
                raise RoutingError(RoutingFailure.INVALID)
            return result.model_validate(data["routes"][0])
        except (ValueError, TypeError, KeyError, IndexError):
            raise RoutingError(RoutingFailure.INVALID) from None


@asynccontextmanager
async def open_router() -> AsyncIterator[Osrm]:
    async with httpx.AsyncClient(
        base_url=str(settings.osrm_url), timeout=OSRM_TIMEOUT_S, trust_env=False
    ) as client:
        yield Osrm(client)
