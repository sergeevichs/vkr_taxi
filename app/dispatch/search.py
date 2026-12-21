"""Один восстанавливаемый шаг S10. Между чтением и записью БД свободна."""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.common import MAX_ID
from app.auth.identity import participants
from app.core.policy import OFFER_TTL, ROUTING_RETRY_DELAYS_S, is_expired
from app.db import clock
from app.dispatch.fleet import load_fleet
from app.dispatch.matching import (
    Candidate,
    OfferQueue,
    ranked_candidates,
)
from app.dispatch.models import DriverOffer
from app.dispatch.offers import expire_offer
from app.dispatch.rules import OfferOutcome
from app.drivers.access import profile_for_user
from app.drivers.models import DriverProfile
from app.geo.osrm import Osrm, RoutingError, RoutingFailure
from app.geo.schemas import Coordinates
from app.orders.changes import transition
from app.orders.events import record_event
from app.orders.locks import lock_car_and_position, lock_orders
from app.orders.models import Assignment, EventType, Order
from app.orders.rules import DispatcherReason, OrderActor, OrderStatus

logger = logging.getLogger(__name__)


class Step(StrEnum):
    INACTIVE = "inactive"
    WAITING = "waiting"
    STALE = "stale"
    BUILT = "built"
    SKIPPED = "skipped"
    OFFERED = "offered"
    EXPIRED = "expired"
    PAUSED = "paused"
    REVIEW = "review"
    UNFULFILLED = "unfulfilled"


@dataclass(frozen=True)
class Search:
    order_id: int
    passenger_id: int
    pickup: Coordinates
    version: int
    round_no: int
    queue: list[dict] | None
    last_position: int
    retries: int
    retry_at: datetime | None

    @classmethod
    def read(cls, order: Order) -> "Search":
        return cls(
            order.id,
            order.passenger_id,
            (order.pickup_lon, order.pickup_lat),
            order.version,
            order.round_no,
            order.candidate_queue,
            order.last_position,
            order.routing_retries,
            order.retry_at,
        )

    def valid_queue(self) -> bool:
        if self.queue is None:
            return self.last_position == 0
        if not isinstance(self.queue, list) or self.last_position > len(self.queue):
            return False
        seen = set()
        for entry in self.queue:
            if (
                not isinstance(entry, dict)
                or entry.keys() != {"driver_id", "vehicle_id"}
                or any(
                    type(value) is not int or not 0 < value <= MAX_ID
                    for value in entry.values()
                )
                or entry["driver_id"] in seen
            ):
                return False
            seen.add(entry["driver_id"])
        return True

    @property
    def cursor(self) -> OfferQueue:
        return OfferQueue(self.queue or [], self.last_position)


def clear_retry(order: Order) -> None:
    order.routing_retries = 0
    order.retry_at = None


async def _routing_failure(
    session: AsyncSession, order: Order, now: datetime, failure: RoutingFailure
) -> Step:
    if order.retry_at is not None:
        order.routing_retries += 1
    n = order.routing_retries
    if failure == RoutingFailure.UNAVAILABLE and n < len(ROUTING_RETRY_DELAYS_S):
        order.retry_at = now + timedelta(seconds=ROUTING_RETRY_DELAYS_S[n])
        return Step.PAUSED
    order.retry_at = None
    order.dispatcher_reason = DispatcherReason.ROUTING_ERROR
    await record_event(
        session,
        order,
        now=now,
        actor_id=None,
        event_type=EventType.REVIEW_REQUESTED,
        from_status=order.status,
        recipients={order.passenger_id},
        reason=failure,
        evidence={
            "round_no": order.round_no,
            "last_position": order.last_position,
            "routing_retries": n,
        },
    )
    return Step.REVIEW


async def _store(
    session: AsyncSession,
    search: Search,
    *,
    queue: list[dict] | None,
    candidate: Candidate | None,
    eta: Decimal | None,
    failure: RoutingFailure | None,
) -> Step | int:
    """Возвращает ID чужого просроченного предложения только после освобождения блокировок."""
    async with session.begin():
        driver_user = None
        cursor = search.cursor
        if entry := cursor.entry:
            driver_user = await session.scalar(
                select(DriverProfile.user_id).where(
                    DriverProfile.id == entry["driver_id"]
                )
            )
        users = {search.passenger_id}
        if driver_user:
            users.add(driver_user)
        await participants(session, users)
        if driver_user:
            driver = await profile_for_user(session, driver_user, lock=True)
            await lock_car_and_position(session, driver)
        order = (await lock_orders(session, {search.order_id})).get(search.order_id)
        if (
            order is None
            or order.status != OrderStatus.SEARCHING
            or order.dispatcher_reason is not None
            or Search.read(order) != search
        ):
            return Step.STALE
        if await session.scalar(
            select(DriverOffer.id).where(
                DriverOffer.order_id == order.id,
                DriverOffer.outcome == OfferOutcome.PENDING,
            )
        ):
            return Step.STALE
        if await session.scalar(
            select(Assignment.id).where(
                Assignment.order_id == order.id, Assignment.ended_at.is_(None)
            )
        ):
            logger.error("Действующее назначение у заказа в поиске %s", order.id)
            return Step.INACTIVE
        now = await clock.database_time(session)
        if entry:
            fresh = await load_fleet(
                session, order_id=order.id, driver_id=entry["driver_id"]
            )
            if cursor.candidate(fresh, search.passenger_id, now) != candidate:
                return Step.STALE
            if candidate and fresh[0].pending:
                return fresh[0].pending[0]
        if failure is not None:
            return await _routing_failure(session, order, now, failure)
        clear_retry(order)
        if search.queue is None:
            order.candidate_queue = queue
            return Step.BUILT
        if reason := cursor.end_reason:
            previous = transition(
                order, OrderStatus.UNFULFILLED, OrderActor.WORKER, now, reason=reason
            )
            await record_event(
                session,
                order,
                now=now,
                actor_id=None,
                event_type=EventType.UNFULFILLED,
                from_status=previous,
                recipients={order.passenger_id},
                reason=reason,
            )
            return Step.UNFULFILLED
        issue = cursor.advance(candidate, eta)
        order.last_position = cursor.last_position
        if not issue:
            return Step.SKIPPED
        offer = DriverOffer(
            order_id=order.id,
            driver_id=candidate.driver_id,
            vehicle_id=candidate.vehicle_id,
            round_no=order.round_no,
            position=order.last_position,
            pickup_eta_s=eta,
            via_dropoff=candidate.dropoff is not None,
            sent_at=now,
            expires_at=now + OFFER_TTL,
        )
        session.add(offer)
        await session.flush()
        await record_event(
            session,
            order,
            now=now,
            actor_id=None,
            event_type=EventType.OFFER_SENT,
            from_status=order.status,
            offer=offer,
            recipients={candidate.user_id},
        )
        return Step.OFFERED


async def search_step(session: AsyncSession, order_id: int, roads: Osrm) -> Step:
    async with session.begin():
        order = await session.get(Order, order_id, populate_existing=True)
        if order is None or order.status != OrderStatus.SEARCHING:
            return Step.INACTIVE
        search = Search.read(order)
        cursor = search.cursor
        pending = await session.scalar(
            select(DriverOffer.id).where(
                DriverOffer.order_id == order_id,
                DriverOffer.outcome == OfferOutcome.PENDING,
            )
        )
        fleet = []
        if pending is None:
            if not search.valid_queue():
                logger.error("Нарушена структура очереди заказа %s", order_id)
                return Step.INACTIVE
            if order.dispatcher_reason is not None or (
                search.retry_at is not None
                and not is_expired(await clock.database_time(session), search.retry_at)
            ):
                return Step.WAITING
            if search.queue is None or cursor.entry:
                fleet = await load_fleet(
                    session,
                    order_id=order_id,
                    driver_id=cursor.entry["driver_id"] if cursor.entry else None,
                )
            now = await clock.database_time(session)
    if pending is not None:
        return Step.EXPIRED if await expire_offer(session, pending) else Step.WAITING

    queue = candidate = eta = failure = None
    try:
        if search.queue is None:
            ranked = await ranked_candidates(
                fleet, search.passenger_id, now, search.pickup, roads.duration
            )
            queue = OfferQueue.from_ranked(ranked).entries
        elif candidate := cursor.candidate(fleet, search.passenger_id, now):
            eta = await candidate.estimate(roads.duration, search.pickup)
    except RoutingError as exc:
        failure = exc.failure

    try:
        result = await _store(
            session, search, queue=queue, candidate=candidate, eta=eta, failure=failure
        )
    except IntegrityError as exc:
        if getattr(exc.orig.__cause__, "constraint_name", None) not in {
            "uq_driver_offers_pending_order",
            "uq_driver_offers_pending_driver",
        }:
            raise
        # Сдвиг курсора откатился вместе с INSERT. Следующий вызов заново прочитает заказ.
        return Step.STALE
    if isinstance(result, int):
        return Step.EXPIRED if await expire_offer(session, result) else Step.STALE
    return result
