"""Снимок заказа. Координаты GeoJSON идут в порядке долгота, широта."""

from datetime import datetime
from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints

from app.api.common import CommandInput, PositiveID
from app.geo.schemas import LineString, Place, Point, TripPlace
from app.orders.models import Order
from app.orders.rules import AssignmentKind, DispatcherReason, OrderStatus

type CatalogKey = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class QuoteInput(CommandInput):
    pickup_id: CatalogKey
    dropoff_id: CatalogKey
    catalog_version: CatalogKey


class OrderInput(CommandInput):
    quote_id: PositiveID


class QuoteAvailability(StrEnum):
    AVAILABLE = "available"
    NO_DRIVER = "no_driver"
    ROUTING_UNAVAILABLE = "routing_unavailable"


class Quote(BaseModel):
    quote_id: int
    pickup: Place
    dropoff: Place
    route_geometry: LineString
    distance_m: float
    duration_s: float
    price_rub: int
    tariff_version: str
    pickup_eta_s: float | None
    availability: QuoteAvailability
    expires_at: datetime
    server_time: datetime


class Receipt(BaseModel):
    order_id: int
    status: OrderStatus
    version: int


def receipt(order: Order) -> Receipt:
    return Receipt(order_id=order.id, status=order.status, version=order.version)


class Trip(Receipt):
    pickup: TripPlace
    dropoff: TripPlace
    price_rub: int
    distance_m: float
    duration_s: float
    created_at: datetime
    trip_started_at: datetime | None
    finished_at: datetime | None
    finish_reason: str | None
    dispatcher_reason: DispatcherReason | None


class AssignedCar(BaseModel):
    assignment_id: int = Field(validation_alias="id")
    kind: AssignmentKind
    driver_name: str
    plate: str
    make: str
    model: str
    color: str
    assigned_at: datetime
    current_since: datetime | None
    arrived_at: datetime | None
    pickup_eta_s: float | None = Field(validation_alias="latest_eta_s")
    eta_updated_at: datetime | None


class PassengerOrder(Trip):
    route_geometry: LineString
    assignment: AssignedCar | None
    allowed_actions: tuple[str, ...]
    server_time: datetime


class ActiveOrder(BaseModel):
    order: PassengerOrder | None
    server_time: datetime


class History(BaseModel):
    items: list[Trip]
    next_cursor: str | None


def trip_places(order: Order) -> tuple[TripPlace, TripPlace]:
    return (
        TripPlace(
            display_address=order.pickup_address,
            point=Point(coordinates=(order.pickup_lon, order.pickup_lat)),
        ),
        TripPlace(
            display_address=order.dropoff_address,
            point=Point(coordinates=(order.dropoff_lon, order.dropoff_lat)),
        ),
    )


def trip_info(order: Order) -> Trip:
    pickup, dropoff = trip_places(order)
    return Trip(
        order_id=order.id,
        status=order.status,
        version=order.version,
        pickup=pickup,
        dropoff=dropoff,
        price_rub=order.price_rub,
        distance_m=order.distance_m,
        duration_s=order.duration_s,
        created_at=order.created_at,
        trip_started_at=order.trip_started_at,
        finished_at=order.finished_at,
        finish_reason=order.finish_reason,
        dispatcher_reason=order.dispatcher_reason,
    )
