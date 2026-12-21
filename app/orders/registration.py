"""М08–М09. Чтение снимка, запросы вне БД и короткая запись с перепроверкой."""

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.identity import load_actor
from app.auth.tokens import SessionRef
from app.core.errors import ServiceError
from app.core.policy import QUOTE_TTL, is_expired
from app.db import clock
from app.db.commands import Command
from app.dispatch.fleet import load_fleet
from app.dispatch.matching import Candidate, eligible, ranked_candidates
from app.drivers.access import require_closed
from app.geo.catalog import Catalog
from app.geo.osrm import Osrm, RoutingError, RoutingFailure
from app.orders import pricing
from app.orders.events import record_event
from app.orders.locks import lock_car_and_position, lock_profiles
from app.orders.models import EventType, Order, TripQuote
from app.orders.obligations import active_order_id
from app.orders.schemas import Quote, QuoteAvailability, QuoteInput, Receipt, receipt


async def create_quote(
    session: AsyncSession,
    ref: SessionRef,
    data: QuoteInput,
    catalog: Catalog,
    roads: Osrm,
) -> Quote:
    async with session.begin():
        actor = await load_actor(session, ref, lock=False)
        await actor.checked_time(session)
    pickup, dropoff = catalog.resolve(
        data.pickup_id, data.dropoff_id, data.catalog_version
    )
    start, end = pickup.point.coordinates, dropoff.point.coordinates
    try:
        trip = await roads.trip(start, end)
    except RoutingError as exc:
        code = {
            RoutingFailure.NO_ROUTE: "route_not_found",
            RoutingFailure.NO_SEGMENT: "point_not_routable",
        }
        raise ServiceError(code.get(exc.failure, "routing_unavailable")) from None

    async with session.begin():
        fleet = await load_fleet(session)
        sampled_at = await clock.database_time(session)
    eta = None
    try:
        group = await ranked_candidates(
            fleet, ref.user_id, sampled_at, start, roads.duration
        )
        availability = (
            QuoteAvailability.AVAILABLE if group else QuoteAvailability.NO_DRIVER
        )
        if group:
            eta = group[0].eta_s
    except RoutingError:
        availability = QuoteAvailability.ROUTING_UNAVAILABLE

    async with session.begin():
        actor = await load_actor(session, ref)
        now = await actor.checked_time(session)
        distance = Decimal(str(trip.distance))
        quote = TripQuote(
            passenger_id=ref.user_id,
            created_at=now,
            expires_at=now + QUOTE_TTL,
            pickup_address=pickup.display_address,
            pickup_lon=start[0],
            pickup_lat=start[1],
            dropoff_address=dropoff.display_address,
            dropoff_lon=end[0],
            dropoff_lat=end[1],
            route_geometry=trip.geometry.model_dump(mode="json"),
            distance_m=distance,
            duration_s=Decimal(str(trip.duration)),
            pickup_eta_s=eta,
            price_rub=pricing.fare_rub(distance),
            tariff_version=pricing.TARIFF_VERSION,
        )
        session.add(quote)
        await session.flush()
        return Quote(
            quote_id=quote.id,
            pickup=pickup,
            dropoff=dropoff,
            route_geometry=trip.geometry,
            distance_m=quote.distance_m,
            duration_s=quote.duration_s,
            price_rub=quote.price_rub,
            tariff_version=quote.tariff_version,
            pickup_eta_s=eta,
            availability=availability,
            expires_at=quote.expires_at,
            server_time=now,
        )


async def _check_quote(
    session: AsyncSession,
    ref: SessionRef,
    command: Command,
    quote_id: int,
    *,
    candidate: Candidate | None = None,
) -> tuple[TripQuote | Receipt, datetime]:
    related = (candidate.user_id,) if candidate else ()
    actor = await load_actor(session, ref, related_user_ids=related)
    profiles = await lock_profiles(session, {ref.user_id, *related})
    if candidate and candidate.user_id in profiles:
        await lock_car_and_position(session, profiles[candidate.user_id])
    query = select(TripQuote).where(
        TripQuote.id == quote_id, TripQuote.passenger_id == ref.user_id
    )
    query = query.with_for_update(key_share=True)
    quote = await session.scalar(query.execution_options(populate_existing=True))
    now = await actor.checked_time(session)
    if saved := await command.replay(session):
        return Receipt.model_validate(saved.response_body), now
    if quote is None:
        raise ServiceError("not_found")
    previous = await session.scalar(
        select(Order.id).where(
            Order.quote_id == quote.id, Order.passenger_id == ref.user_id
        )
    )
    if previous is not None:
        raise ServiceError("quote_already_used", details={"order_id": previous})
    if is_expired(now, quote.expires_at):
        raise ServiceError("quote_expired")
    if quote.pickup_eta_s is None:
        raise ServiceError("quote_not_confirmable")
    if profile := profiles.get(ref.user_id):
        require_closed(profile)
    if await active_order_id(session, ref.user_id) is not None:
        raise ServiceError("active_order_exists")
    return quote, now


async def register_order(
    session: AsyncSession, ref: SessionRef, key: UUID, quote_id: int, roads: Osrm
) -> Receipt:
    command = Command(ref.user_id, "order.register", key, {"quote_id": quote_id})
    for _attempt in range(2):
        async with session.begin():
            quote, _ = await _check_quote(session, ref, command, quote_id)
            if isinstance(quote, Receipt):
                return quote
            pickup = (quote.pickup_lon, quote.pickup_lat)
            fleet = await load_fleet(session)
            sampled_at = await clock.database_time(session)

        candidate = None
        try:
            group = await ranked_candidates(
                fleet, ref.user_id, sampled_at, pickup, roads.duration
            )
            if group:
                candidate = group[0].candidate
            failure = "no_driver"
        except RoutingError:
            failure = "routing_unavailable"

        try:
            async with session.begin():
                quote, now = await _check_quote(
                    session, ref, command, quote_id, candidate=candidate
                )
                if isinstance(quote, Receipt):
                    return quote
                if candidate is None:
                    raise ServiceError(failure)
                fresh = await load_fleet(session, driver_id=candidate.driver_id)
                if not fresh or eligible(fresh[0], ref.user_id, now) != candidate:
                    continue
                order = Order(
                    passenger_id=ref.user_id,
                    quote_id=quote.id,
                    created_at=now,
                    **quote.snapshot(),
                )
                session.add(order)
                await session.flush()
                await record_event(
                    session,
                    order,
                    event_type=EventType.CREATED,
                    now=now,
                    actor_id=ref.user_id,
                    from_status=None,
                    recipients={ref.user_id},
                )
                result = receipt(order)
                command.save(session, now, 201, result.model_dump(mode="json"))
                return result
        except IntegrityError as exc:
            if getattr(exc.orig.__cause__, "constraint_name", None) not in {
                "uq_orders_quote_id",
                "uq_orders_active_passenger",
                "uq_idempotency_records_actor_id_operation_request_key",
            }:
                raise
            async with session.begin():
                checked, _ = await _check_quote(session, ref, command, quote_id)
                if isinstance(checked, Receipt):
                    return checked
    raise ServiceError("temporarily_unavailable")
