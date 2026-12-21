"""М10–М13. Снимки собственных поездок, история и отмена."""

from uuid import UUID

from sqlalchemy import and_, func, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.identity import load_actor
from app.auth.tokens import SessionRef
from app.core.errors import ServiceError
from app.db.commands import Command
from app.dispatch.models import DriverOffer
from app.dispatch.offers import close_offer
from app.dispatch.rules import OfferOutcome
from app.drivers.access import profile_for_user
from app.drivers.models import DriverProfile
from app.drivers.rules import ShiftState
from app.drivers.shifts import finish_closing
from app.orders.changes import release, transition
from app.orders.events import record_event
from app.orders.models import Assignment, EventType, Order, TripQuote
from app.orders.pagination import decode_cursor, order_cursor
from app.orders.rules import (
    ACTIVE_STATUSES,
    AssignmentKind,
    DispatcherReason,
    OrderActor,
    OrderStatus,
    passenger_actions,
)
from app.orders.schemas import (
    ActiveOrder,
    AssignedCar,
    History,
    PassengerOrder,
    Receipt,
    receipt,
    trip_info,
)


async def _snapshot(
    session: AsyncSession, ref: SessionRef, order_id: int | None
) -> ActiveOrder:
    async with session.begin():
        actor = await load_actor(session, ref, lock=False)
        # Только актуальная машина или последняя у действительно начатой поездки.
        job_id = (
            select(Assignment.id)
            .where(
                Assignment.order_id == Order.id,
                or_(Assignment.ended_at.is_(None), Order.trip_started_at.is_not(None)),
            )
            .order_by(Assignment.id.desc())
            .limit(1)
            .correlate(Order)
            .scalar_subquery()
        )
        query = (
            select(Order, TripQuote.route_geometry, Assignment)
            .join(TripQuote, TripQuote.id == Order.quote_id)
            .outerjoin(Assignment, Assignment.id == job_id)
            .where(Order.passenger_id == ref.user_id)
            .execution_options(populate_existing=True)
        )
        if order_id is None:
            query = query.where(Order.status.in_(ACTIVE_STATUSES))
        else:
            query = query.where(Order.id == order_id)
        row = (await session.execute(query)).one_or_none()
        now = await actor.checked_time(session)
        if row is None:
            if order_id is not None:
                raise ServiceError("not_found")
            return ActiveOrder(order=None, server_time=now)
        order, geometry, job = row
        result = PassengerOrder(
            **trip_info(order).model_dump(),
            route_geometry=geometry,
            assignment=AssignedCar.model_validate(job, from_attributes=True)
            if job
            else None,
            allowed_actions=passenger_actions(order.status, own_order=True),
            server_time=now,
        )
        if result.assignment and order.dispatcher_reason == DispatcherReason.BREAKDOWN:
            result.assignment.pickup_eta_s = None
            result.assignment.eta_updated_at = None
        return ActiveOrder(order=result, server_time=now)


async def active_order(session: AsyncSession, ref: SessionRef) -> ActiveOrder:
    return await _snapshot(session, ref, None)


async def details(
    session: AsyncSession, ref: SessionRef, order_id: int
) -> PassengerOrder:
    return (await _snapshot(session, ref, order_id)).order


async def history(
    session: AsyncSession, ref: SessionRef, cursor: str | None, limit: int
) -> History:
    async with session.begin():
        actor = await load_actor(session, ref, lock=False)
        await actor.checked_time(session)
        query = select(Order).where(Order.passenger_id == ref.user_id)
        if cursor is not None:
            created, oid = decode_cursor(cursor)
            query = query.where(
                tuple_(Order.created_at, Order.id) < tuple_(created, oid)
            )
        orders = (
            await session.scalars(
                query.order_by(Order.created_at.desc(), Order.id.desc())
                .limit(limit + 1)
                .execution_options(populate_existing=True)
            )
        ).all()
        next_cursor = None
        if len(orders) > limit:
            last = orders[limit - 1]
            next_cursor = order_cursor(last.created_at, last.id)
        return History(
            items=[trip_info(item) for item in orders[:limit]], next_cursor=next_cursor
        )


async def _participant(
    session: AsyncSession, order_id: int, passenger_id: int
) -> int | None:
    return await session.scalar(
        select(DriverProfile.user_id)
        .select_from(Order)
        .outerjoin(
            DriverOffer,
            and_(
                DriverOffer.order_id == Order.id,
                DriverOffer.outcome == OfferOutcome.PENDING,
            ),
        )
        .outerjoin(
            Assignment,
            and_(Assignment.order_id == Order.id, Assignment.ended_at.is_(None)),
        )
        .join(
            DriverProfile,
            DriverProfile.id
            == func.coalesce(DriverOffer.driver_id, Assignment.driver_id),
        )
        .where(Order.id == order_id, Order.passenger_id == passenger_id)
    )


async def cancel(
    session: AsyncSession, ref: SessionRef, key: UUID, order_id: int
) -> Receipt:
    command = Command(ref.user_id, "order.cancel", key, {"order_id": order_id})
    for _ in range(2):
        async with session.begin():
            user_id = await _participant(session, order_id, ref.user_id)
            actor = await load_actor(
                session, ref, related_user_ids=(user_id,) if user_id else ()
            )
            driver = (
                await profile_for_user(session, user_id, lock=True) if user_id else None
            )
            order = await session.scalar(
                select(Order)
                .where(Order.id == order_id, Order.passenger_id == ref.user_id)
                .with_for_update(key_share=True)
                .execution_options(populate_existing=True)
            )
            if order is None:
                await actor.checked_time(session)
                raise ServiceError("not_found")
            if user_id != await _participant(session, order_id, ref.user_id):
                continue
            offer = await session.scalar(
                select(DriverOffer)
                .where(
                    DriverOffer.order_id == order_id,
                    DriverOffer.outcome == OfferOutcome.PENDING,
                )
                .with_for_update(key_share=True)
                .execution_options(populate_existing=True)
            )
            job = await session.scalar(
                select(Assignment)
                .where(Assignment.order_id == order_id, Assignment.ended_at.is_(None))
                .with_for_update(key_share=True)
                .execution_options(populate_existing=True)
            )
            now = await actor.checked_time(session)
            if saved := await command.replay(session):
                return Receipt.model_validate(saved.response_body)
            question = order.dispatcher_reason
            reason = "passenger_cancelled"
            previous = transition(
                order, OrderStatus.CANCELLED, OrderActor.PASSENGER, now, reason=reason
            )
            if offer:
                close_offer(offer, now, OfferOutcome.REVOKED)
            if job:
                release(job, now, reason)
                if (
                    question == DispatcherReason.BREAKDOWN
                    and job.kind == AssignmentKind.CURRENT
                ):
                    driver.accepts_offers = False
                    driver.shift_state = ShiftState.CLOSING
                await finish_closing(session, driver)
            recipients = {ref.user_id}
            if user_id:
                recipients.add(user_id)
            await record_event(
                session,
                order,
                now=now,
                event_type=EventType.CANCELLED,
                actor_id=ref.user_id,
                from_status=previous,
                recipients=recipients,
                offer=offer,
                assignment=job,
                reason=reason,
                evidence={"offer_outcome": offer.outcome} if offer else None,
            )
            result = receipt(order)
            command.save(session, now, 200, result.model_dump(mode="json"))
            return result
    raise ServiceError("temporarily_unavailable")
