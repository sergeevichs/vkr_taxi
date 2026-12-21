"""Фиксированные входы V05. Номера водителей и их ответы не зависят от ранжирования."""

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

from app.dispatch.matching import ActiveTrip, DriverFacts
from app.drivers.rules import ReviewStatus, ShiftState
from app.geo.catalog import get_catalog
from app.geo.schemas import Coordinates
from app.orders.rules import OrderStatus

ZERO = datetime(2000, 1, 1, tzinfo=UTC)


def point(place_id: str) -> Coordinates:
    return get_catalog().places[place_id].point.coordinates


@dataclass(frozen=True)
class Driver:
    driver_id: int
    origin: str
    dropoff: str | None = None
    has_next: bool = False
    age_s: int = 5
    accuracy_m: int = 10
    contact_age_s: int = 0
    accepts: bool = True
    reply_s: float | None = 3  # None означает молчание.

    def facts(self) -> DriverFacts:
        vehicle_id = 200 + self.driver_id
        trip = None
        if self.dropoff:
            trip = ActiveTrip(
                10 + self.driver_id,
                vehicle_id,
                OrderStatus.IN_TRIP,
                point(self.dropoff),
            )
        return DriverFacts(
            driver_id=self.driver_id,
            user_id=100 + self.driver_id,
            vehicle_id=vehicle_id,
            shift_no=1,
            origin=point(self.origin),
            active=True,
            driver_status=ReviewStatus.APPROVED,
            vehicle_status=ReviewStatus.APPROVED,
            serviceable=True,
            shift_state=ShiftState.OPEN,
            accepts_offers=True,
            last_seen_at=ZERO - timedelta(seconds=self.contact_age_s),
            measured_at=ZERO - timedelta(seconds=self.age_s),
            accuracy_m=self.accuracy_m,
            current=trip,
            has_next=self.has_next,
        )


@dataclass(frozen=True)
class Request:
    request_id: int
    passenger_id: int
    pickup: str = "sobornaya-13b"
    destination: str = "sovetskaya-134"
    registered_at: float = 0


@dataclass(frozen=True)
class Delay:
    driver_id: int
    at_s: int
    duration_s: int


@dataclass(frozen=True)
class Scenario:
    scenario_id: int
    drivers: tuple[Driver, ...]
    requests: tuple[Request, ...] = (Request(1, 10),)
    delay: Delay | None = None


FREE = (
    Driver(1, "sovetskaya-17"),
    Driver(2, "lenina-3a"),
    Driver(3, "moskovskaya-67"),
    Driver(4, "zagorodnaya-13"),
)
BUSY = (
    Driver(1, "moskovskaya-67"),
    Driver(2, "lenina-3a", "sovetskaya-17"),
    Driver(3, "sobornaya-17", "sovetskaya-17", has_next=True),
)

SCENARIOS = (
    Scenario(1, FREE),
    Scenario(
        2,
        (
            Driver(1, "oktyabrskaya-8"),
            Driver(2, "sovetskaya-134"),
            Driver(3, "zagorodnaya-13"),
        ),
    ),
    Scenario(3, BUSY),
    Scenario(4, BUSY, delay=Delay(2, at_s=10, duration_s=240)),
    Scenario(
        5, (replace(FREE[0], accepts=False), replace(FREE[1], reply_s=None), *FREE[2:])
    ),
    Scenario(
        6,
        (FREE[0], Driver(2, "sobornaya-17", "sovetskaya-17", has_next=True)),
        requests=(Request(1, 10), Request(2, 11)),
    ),
    Scenario(
        7,
        (
            Driver(1, "zagorodnaya-13"),
            Driver(2, "sobornaya-13", accuracy_m=80),
            Driver(3, "sovetskaya-18", "sobornaya-17", age_s=45),
        ),
    ),
)
