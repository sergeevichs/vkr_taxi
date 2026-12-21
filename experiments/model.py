"""События V05. Часы модели меняются только при переходе к следующему событию."""

from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from itertools import count

from app.core.policy import OFFER_TTL, SYNC_INTERVAL_S, is_expired
from app.dispatch.matching import (
    ActiveTrip,
    Candidate,
    DriverFacts,
    OfferQueue,
    Strategy,
    eligible,
    estimate_path,
    ranked_candidates,
    score,
)
from app.dispatch.rules import OfferOutcome, pending_outcome
from app.geo.movement import along_route
from app.geo.osrm import Osrm, RoadTrip, RoutingError
from app.geo.schemas import Coordinates
from app.orders.rules import AssignmentKind, OrderStatus
from experiments.metrics import Result
from experiments.scenarios import ZERO, Request, Scenario, point


def seconds(instant: datetime) -> float:
    return (instant - ZERO).total_seconds()


@dataclass
class Run:
    events: list[dict] = field(default_factory=list)
    positions: list[dict] = field(default_factory=list)
    results: list[Result] = field(default_factory=list)

    def log(self, now: datetime, event: str, **fields):
        self.events.append(dict(at=seconds(now), event=event, **fields))


@dataclass
class Offer:
    offer_id: int
    driver_id: int
    expires_at: datetime
    reply_at: datetime | None


@dataclass
class Search:
    request: Request
    queue: OfferQueue | None = None
    offer: Offer | None = None
    offer_count: int = 0


@dataclass
class Pickup:
    search: Search
    assignment_id: int
    assigned_at: float
    forecast: float
    path: RoadTrip


@dataclass
class Car:
    facts: DriverFacts
    location: Coordinates
    leg: RoadTrip | None = None
    end: datetime | None = None
    resume: datetime | None = None
    pickup: Pickup | None = None

    def drive(self, trip: RoadTrip, now: datetime):
        self.leg = trip
        self.end = now + timedelta(seconds=trip.duration)
        self.resume = now

    def measure(self, now: datetime) -> Coordinates:
        if self.leg is None:
            return self.location
        remaining = (self.end - max(now, self.resume)).total_seconds()
        return along_route(
            self.leg.geometry, self.leg.duration - remaining, self.leg.duration
        )

    def start_pickup(self, now: datetime):
        job = self.pickup
        trip = ActiveTrip(
            job.assignment_id,
            self.facts.vehicle_id,
            OrderStatus.EN_ROUTE,
            point(job.search.request.destination),
        )
        self.facts = replace(self.facts, current=trip, has_next=False)
        self.drive(job.path, now)


class Simulation:
    """Один независимый прогон. Все факты подбора берутся из последней передачи GPS."""

    def __init__(self, case: Scenario, strategy: Strategy, roads: Osrm):
        self.case = case
        self.strategy = strategy
        self.roads = roads
        self.trace = Run()
        self.cars: dict[int, Car] = {}
        self.inputs = {driver.driver_id: driver for driver in case.drivers}
        self.searches = [
            Search(r)
            for r in sorted(
                case.requests, key=lambda r: (r.registered_at, r.request_id)
            )
        ]
        self.offers = count(1)
        self.assignments = count(1)
        self.next_gps = ZERO + timedelta(seconds=SYNC_INTERVAL_S)
        self.delay_at = (
            ZERO + timedelta(seconds=case.delay.at_s) if case.delay else None
        )

    async def run(self) -> Run:
        for driver in self.case.drivers:
            facts = driver.facts()
            car = self.cars[driver.driver_id] = Car(facts, facts.origin)
            if facts.current:
                car.drive(
                    await self.roads.trip(facts.origin, facts.current.dropoff), ZERO
                )

        now = ZERO
        while len(self.trace.results) < len(self.case.requests):
            self.move(now)
            # Срок действует до границы. При равенстве сначала закрываются все просроченные.
            for search in self.searches.copy():
                if search.offer and is_expired(now, search.offer.expires_at):
                    await self.answer(now, search)
            for search in self.searches.copy():
                if search.offer and search.offer.reply_at == now:
                    await self.answer(now, search)
            for search in self.searches.copy():
                if search.offer is None and search.request.registered_at <= seconds(
                    now
                ):
                    await self.issue(now, search)

            now = self.next_time()
        self.trace.results.sort(key=lambda r: r.request_id)
        return self.trace

    def next_time(self) -> datetime:
        upcoming = [self.next_gps]
        if self.delay_at:
            upcoming.append(self.delay_at)
        upcoming.extend(c.end for c in self.cars.values() if c.end is not None)
        for search in self.searches:
            if offer := search.offer:
                upcoming.append(offer.expires_at)
                if offer.reply_at:
                    upcoming.append(offer.reply_at)
            else:
                upcoming.append(ZERO + timedelta(seconds=search.request.registered_at))
        return min(upcoming)

    def move(self, now: datetime):
        delay = self.case.delay
        if now == self.delay_at:
            car = self.cars[delay.driver_id]
            if car.end is None or now >= car.end:
                raise ValueError("Задержка должна начаться до высадки")
            pause = timedelta(seconds=delay.duration_s)
            car.end += pause
            car.resume = now + pause
            self.trace.log(
                now, "delay", driver_id=delay.driver_id, duration_s=delay.duration_s
            )
            self.delay_at = None
        for car in self.cars.values():
            while car.end == now:
                self.finish_leg(now, car)
        if now == self.next_gps:
            for car in self.cars.values():
                location = car.measure(now)
                car.facts = replace(
                    car.facts, origin=location, measured_at=now, last_seen_at=now
                )
                self.trace.positions.append(
                    dict(
                        at=seconds(now),
                        driver_id=car.facts.driver_id,
                        coordinates=location,
                    )
                )
            self.next_gps += timedelta(seconds=SYNC_INTERVAL_S)

    async def duration(self, start, end):
        # В V05 отсутствие даже одного нужного маршрута делает сравнение невалидным.
        try:
            return await self.roads.duration(start, end)
        except RoutingError as exc:
            raise ValueError(
                f"Недоступен путь V05 {start} → {end}, {exc.failure}"
            ) from exc

    def finish_leg(self, now: datetime, car: Car):
        driver_id = car.facts.driver_id
        car.location = car.leg.geometry.coordinates[-1]
        car.leg = car.end = None
        if car.facts.current.status == OrderStatus.IN_TRIP:
            self.trace.log(now, "dropoff", driver_id=driver_id)
            if car.pickup:
                car.start_pickup(now)
            else:
                # Бронь другой фоновой поездки остаётся занята до конца наблюдения.
                car.facts = replace(car.facts, current=None)
            return
        job = car.pickup
        request = job.search.request
        self.trace.log(
            now,
            "arrived",
            driver_id=driver_id,
            request_id=request.request_id,
            assignment_id=job.assignment_id,
        )
        self.trace.results.append(
            Result(
                self.case.scenario_id,
                request.request_id,
                self.strategy,
                request.registered_at,
                "arrived",
                offer_count=job.search.offer_count,
                first_driver_id=driver_id,
                first_assigned_at=job.assigned_at,
                arriving_driver_id=driver_id,
                arriving_assignment_id=job.assignment_id,
                arriving_assigned_at=job.assigned_at,
                forecast_at_assignment_s=job.forecast,
                arrived_at=seconds(now),
            )
        )
        car.facts = replace(
            car.facts, current=replace(car.facts.current, status=OrderStatus.ARRIVED)
        )

    async def assign(
        self, now: datetime, search: Search, candidate: Candidate, car: Car
    ):
        request = search.request
        pickup = point(request.pickup)
        # В очереди используется последний GPS. Здесь наблюдаем движение ровно в момент согласия.
        if candidate.kind == AssignmentKind.NEXT:
            path = await self.roads.trip(candidate.dropoff, pickup)
            forecast = score(
                self.strategy,
                first_s=(car.end - now).total_seconds(),
                via_dropoff=True,
                second_s=path.duration,
            )
        else:
            path = await self.roads.trip(car.location, pickup)
            if self.strategy == Strategy.DIRECT_FREE:
                forecast = await estimate_path(
                    self.duration, car.location, pickup, strategy=self.strategy
                )
            else:
                forecast = score(self.strategy, first_s=path.duration)
        job = car.pickup = Pickup(
            search, next(self.assignments), seconds(now), float(forecast), path
        )
        if candidate.kind == AssignmentKind.NEXT:
            car.facts = replace(car.facts, has_next=True)
        else:
            car.start_pickup(now)
        self.trace.log(
            now,
            "accepted",
            request_id=request.request_id,
            driver_id=candidate.driver_id,
            offer_id=search.offer.offer_id,
            assignment_id=job.assignment_id,
            kind=candidate.kind,
            forecast_s=job.forecast,
            road_to_pickup_s=path.duration,
        )
        self.searches.remove(search)

    async def answer(self, now: datetime, search: Search):
        offer = search.offer
        driver_id = offer.driver_id
        car = self.cars[driver_id]
        candidate = None
        if self.inputs[driver_id].accepts and not is_expired(now, offer.expires_at):
            candidate = eligible(
                car.facts,
                search.request.passenger_id,
                now,
                self.strategy,
                answering_offer_id=offer.offer_id,
            )
        requested = OfferOutcome.DECLINED
        if self.inputs[driver_id].accepts:
            requested = OfferOutcome.ACCEPTED if candidate else OfferOutcome.REVOKED
        outcome = pending_outcome(now, offer.expires_at, requested)
        car.facts = replace(car.facts, pending=None)
        if outcome == OfferOutcome.ACCEPTED:
            await self.assign(now, search, candidate, car)
        else:
            self.trace.log(
                now,
                outcome,
                driver_id=driver_id,
                request_id=search.request.request_id,
                offer_id=offer.offer_id,
            )
        search.offer = None

    async def issue(self, now: datetime, search: Search):
        request = search.request
        pickup = point(request.pickup)
        fleet = [car.facts for car in self.cars.values()]
        if search.queue is None:
            ranked = await ranked_candidates(
                fleet, request.passenger_id, now, pickup, self.duration, self.strategy
            )
            search.queue = OfferQueue.from_ranked(ranked)
            self.trace.log(
                now,
                "ranked",
                request_id=request.request_id,
                candidates=[
                    dict(entry, eta_s=float(row.eta_s))
                    for entry, row in zip(search.queue.entries, ranked, strict=True)
                ],
            )
        queue = search.queue
        while entry := queue.entry:
            candidate = queue.candidate(fleet, request.passenger_id, now, self.strategy)
            eta = (
                await candidate.estimate(self.duration, pickup, self.strategy)
                if candidate
                else None
            )
            if not queue.advance(candidate, eta):
                self.trace.log(
                    now,
                    "skipped",
                    request_id=request.request_id,
                    position=queue.last_position,
                    **entry,
                )
                continue
            driver_id = candidate.driver_id
            spec = self.inputs[driver_id]
            reply = (
                now + timedelta(seconds=spec.reply_s)
                if spec.reply_s is not None
                else None
            )
            offer = search.offer = Offer(
                next(self.offers), driver_id, now + OFFER_TTL, reply
            )
            search.offer_count += 1
            car = self.cars[driver_id]
            car.facts = replace(car.facts, pending=(offer.offer_id, offer.expires_at))
            self.trace.log(
                now,
                "offered",
                request_id=request.request_id,
                offer_id=offer.offer_id,
                position=queue.last_position,
                eta_s=float(eta),
                expires_at=seconds(offer.expires_at),
                **entry,
            )
            return
        self.trace.log(
            now, "unfulfilled", request_id=request.request_id, reason=queue.end_reason
        )
        self.trace.results.append(
            Result(
                self.case.scenario_id,
                request.request_id,
                self.strategy,
                request.registered_at,
                "unfulfilled",
                reason=queue.end_reason,
                offer_count=search.offer_count,
            )
        )
        self.searches.remove(search)
