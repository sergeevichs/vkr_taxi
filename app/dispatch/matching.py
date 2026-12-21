"""Единый допуск S07 и оценка пути для подбора и действующего назначения."""

from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from app.core.policy import is_expired
from app.dispatch.rules import DIRECT_SPEED_KMH, can_offer_pickup
from app.drivers.rules import (
    PositionStatus,
    ReviewStatus,
    ShiftState,
    has_contact,
    position_status,
    vehicle_available,
)
from app.geo.distance import distance_m
from app.geo.osrm import RoutingError, RoutingFailure
from app.geo.schemas import Coordinates
from app.orders.rules import AssignmentKind, OrderStatus

type RoadTime = Callable[[Coordinates, Coordinates], Awaitable[float]]


class Strategy(StrEnum):
    DIRECT_FREE = "А"
    ROAD_FREE = "Б"
    ROAD_WITH_BUSY = "В"


DEFAULT_STRATEGY = Strategy.ROAD_WITH_BUSY


@dataclass(frozen=True)
class ActiveTrip:
    assignment_id: int
    vehicle_id: int
    status: OrderStatus
    dropoff: Coordinates
    under_review: bool = False


@dataclass(frozen=True, kw_only=True)
class DriverFacts:
    driver_id: int
    user_id: int
    vehicle_id: int
    shift_no: int
    origin: Coordinates
    active: bool
    driver_status: ReviewStatus
    vehicle_status: ReviewStatus
    serviceable: bool
    shift_state: ShiftState
    accepts_offers: bool
    last_seen_at: datetime | None
    measured_at: datetime
    accuracy_m: float
    current: ActiveTrip | None = None
    has_next: bool = False
    pending: tuple[int, datetime] | None = None
    declined: bool = False


@dataclass(frozen=True)
class Candidate:
    """Равенство после повторного допуска означает тот же путь и обязательства."""

    driver_id: int
    user_id: int
    vehicle_id: int
    shift_no: int
    origin: Coordinates
    assignment_id: int | None
    dropoff: Coordinates | None

    @property
    def kind(self) -> AssignmentKind:
        return (
            AssignmentKind.NEXT
            if self.assignment_id is not None
            else AssignmentKind.CURRENT
        )

    async def estimate(
        self,
        duration: RoadTime,
        pickup: Coordinates,
        strategy: Strategy = DEFAULT_STRATEGY,
    ) -> Decimal | None:
        return await estimate_path(
            duration, self.origin, pickup, dropoff=self.dropoff, strategy=strategy
        )


@dataclass(frozen=True)
class Ranked:
    candidate: Candidate
    eta_s: Decimal


def eligible(
    driver: DriverFacts,
    passenger_id: int,
    now: datetime,
    strategy: Strategy = DEFAULT_STRATEGY,
    *,
    answering_offer_id: int | None = None,
) -> Candidate | None:
    if (
        not driver.active
        or driver.user_id == passenger_id
        or driver.driver_status != ReviewStatus.APPROVED
        or not vehicle_available(driver.vehicle_status, driver.serviceable)
        or driver.shift_state != ShiftState.OPEN
        or not driver.accepts_offers
        or not has_contact(now, driver.last_seen_at)
        or position_status(now, driver.measured_at, driver.accuracy_m)
        != PositionStatus.USABLE
        or driver.declined
        or driver.has_next
    ):
        return None
    if driver.pending:
        offer_id, expires_at = driver.pending
        if offer_id != answering_offer_id and not is_expired(now, expires_at):
            return None
    trip = driver.current
    if trip and (
        strategy != Strategy.ROAD_WITH_BUSY
        or trip.status != OrderStatus.IN_TRIP
        or trip.vehicle_id != driver.vehicle_id
        or trip.under_review
    ):
        return None
    return Candidate(
        driver.driver_id,
        driver.user_id,
        driver.vehicle_id,
        driver.shift_no,
        driver.origin,
        trip.assignment_id if trip else None,
        trip.dropoff if trip else None,
    )


def score(
    strategy: Strategy,
    *,
    direct_m: float | None = None,
    first_s: float | None = None,
    via_dropoff: bool = False,
    second_s: float | None = None,
) -> Decimal | None:
    """Участки даны в порядке движения. Ограничение новой выдачи здесь не действует."""
    if via_dropoff:
        if strategy != Strategy.ROAD_WITH_BUSY or first_s is None or second_s is None:
            return None
        return Decimal(str(first_s)) + Decimal(str(second_s))
    if strategy == Strategy.DIRECT_FREE:
        if direct_m is None:
            return None
        return Decimal(str(direct_m)) * Decimal("3.6") / DIRECT_SPEED_KMH
    return None if first_s is None else Decimal(str(first_s))


async def estimate_path(
    duration: RoadTime,
    origin: Coordinates,
    pickup: Coordinates,
    *,
    dropoff: Coordinates | None = None,
    strategy: Strategy = DEFAULT_STRATEGY,
) -> Decimal | None:
    if strategy == Strategy.DIRECT_FREE:
        meters = distance_m(origin[1], origin[0], pickup[1], pickup[0])
        return score(strategy, direct_m=meters, via_dropoff=dropoff is not None)
    try:
        first = await duration(origin, dropoff or pickup)
        second = await duration(dropoff, pickup) if dropoff is not None else None
    except RoutingError as exc:
        if exc.failure in (RoutingFailure.NO_ROUTE, RoutingFailure.NO_SEGMENT):
            return None
        raise
    return score(
        strategy, first_s=first, second_s=second, via_dropoff=dropoff is not None
    )


def rank(estimates: Iterable[tuple[Candidate, Decimal | None]]) -> list[Ranked]:
    usable = [
        Ranked(c, eta)
        for c, eta in estimates
        if eta is not None and can_offer_pickup(eta)
    ]
    return sorted(usable, key=lambda x: (x.eta_s, x.candidate.driver_id))


async def ranked_candidates(
    fleet: Iterable[DriverFacts],
    passenger_id: int,
    now: datetime,
    pickup: Coordinates,
    duration: RoadTime,
    strategy: Strategy = DEFAULT_STRATEGY,
) -> list[Ranked]:
    """Вызывать после освобождения БД. Технический сбой отменяет оценку всей группы."""
    candidates = {}
    for driver in fleet:
        candidate = eligible(driver, passenger_id, now, strategy)
        if candidate is not None:
            if candidates.setdefault(candidate.driver_id, candidate) != candidate:
                raise ValueError("Разные исходные данные одного водителя")
    estimates = []
    for driver_id in sorted(candidates):
        c = candidates[driver_id]
        eta = await c.estimate(duration, pickup, strategy)
        estimates.append((c, eta))
    return rank(estimates)


@dataclass
class OfferQueue:
    """Порядок одного раунда фиксирован. Перед каждой выдачей нужны свежие факты."""

    entries: list[dict]
    last_position: int = 0

    @classmethod
    def from_ranked(cls, ranked: list[Ranked]) -> "OfferQueue":
        return cls(
            [
                {
                    "driver_id": r.candidate.driver_id,
                    "vehicle_id": r.candidate.vehicle_id,
                }
                for r in ranked
            ]
        )

    @property
    def entry(self) -> dict | None:
        if self.last_position < len(self.entries):
            return self.entries[self.last_position]

    @property
    def end_reason(self) -> str | None:
        if self.entry is None:
            return "queue_exhausted" if self.entries else "no_driver"

    def candidate(
        self,
        fleet: Iterable[DriverFacts],
        passenger_id: int,
        now: datetime,
        strategy: Strategy = DEFAULT_STRATEGY,
    ) -> Candidate | None:
        if entry := self.entry:
            for driver in fleet:
                if (
                    driver.driver_id == entry["driver_id"]
                    and driver.vehicle_id == entry["vehicle_id"]
                ):
                    return eligible(driver, passenger_id, now, strategy)

    def advance(self, candidate: Candidate | None, eta_s: Decimal | None) -> bool:
        """Пропуск и выдача расходуют одну позицию. Технический сбой сюда не попадает."""
        self.last_position += 1
        return candidate is not None and can_offer_pickup(eta_s)
