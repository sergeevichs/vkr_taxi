"""М25. Позиция, источник, предложение и оба назначения читаются одним SELECT."""

from datetime import datetime

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.auth.identity import load_actor
from app.auth.models import AuthSession
from app.auth.tokens import SessionRef
from app.core.errors import ServiceError
from app.core.policy import is_expired
from app.dispatch.models import DriverOffer
from app.dispatch.rules import OfferOutcome
from app.drivers.access import current_position
from app.drivers.models import DriverPosition, DriverProfile
from app.drivers.positions import can_claim
from app.drivers.rules import ShiftState, has_contact, position_status
from app.drivers.schemas import DriverJob, DriverState, Offer
from app.orders.models import Assignment, Order, TripQuote
from app.orders.rules import AssignmentKind, driver_actions, no_show_available_at
from app.orders.schemas import trip_info, trip_places


def _snapshot(user_id: int):
    offered_order = aliased(Order)
    return (
        select(
            DriverProfile,
            AuthSession,
            DriverPosition,
            DriverOffer,
            offered_order,
            Assignment,
            Order,
            TripQuote.route_geometry,
        )
        .select_from(DriverProfile)
        .outerjoin(
            AuthSession,
            and_(
                AuthSession.id == DriverProfile.position_session_id,
                AuthSession.user_id == DriverProfile.user_id,
            ),
        )
        .outerjoin(DriverPosition, DriverPosition.driver_id == DriverProfile.id)
        .outerjoin(
            DriverOffer,
            and_(
                DriverOffer.driver_id == DriverProfile.id,
                DriverOffer.outcome == OfferOutcome.PENDING,
            ),
        )
        .outerjoin(offered_order, offered_order.id == DriverOffer.order_id)
        .outerjoin(
            Assignment,
            and_(
                Assignment.driver_id == DriverProfile.id, Assignment.ended_at.is_(None)
            ),
        )
        .outerjoin(Order, Order.id == Assignment.order_id)
        .outerjoin(TripQuote, TripQuote.id == Order.quote_id)
        .where(DriverProfile.user_id == user_id)
        .execution_options(populate_existing=True)
    )


def _job(job: Assignment, order: Order, geometry: dict, now: datetime) -> DriverJob:
    return DriverJob(
        **trip_info(order).model_dump(),
        assignment_id=job.id,
        kind=job.kind,
        vehicle_id=job.vehicle_id,
        assigned_at=job.assigned_at,
        current_since=job.current_since,
        arrived_at=job.arrived_at,
        no_show_available_at=no_show_available_at(job.arrived_at),
        allowed_actions=driver_actions(
            order.status,
            kind=job.kind,
            now=now,
            arrived_at=job.arrived_at,
            question=order.dispatcher_reason,
        ),
        route_geometry=geometry,
    )


def _offer(offer: DriverOffer, order: Order) -> Offer:
    pickup, dropoff = trip_places(order)
    return Offer(
        offer_id=offer.id,
        order_id=order.id,
        version=order.version,
        pickup=pickup,
        dropoff=dropoff,
        price_rub=order.price_rub,
        pickup_eta_s=offer.pickup_eta_s,
        sent_at=offer.sent_at,
        expires_at=offer.expires_at,
    )


async def driver_state(session: AsyncSession, ref: SessionRef) -> DriverState:
    async with session.begin():
        actor = await load_actor(session, ref)
        rows = (await session.execute(_snapshot(actor.user.id))).all()
        now = await actor.checked_time(session)
        if not rows:
            raise ServiceError("role_forbidden")
        driver, sender, position, offer, offered_order = rows[0][:5]
        active = driver.shift_state != ShiftState.CLOSED
        latest = current_position(driver, position)
        measured_at = latest.measured_at if latest else None
        jobs = {}
        current_offer = None
        if active:
            for row in rows:
                job, order, geometry = row[5:]
                if job is not None:
                    jobs[job.kind] = _job(job, order, geometry, now)
            if offer is not None and not is_expired(now, offer.expires_at):
                current_offer = _offer(offer, offered_order)
        return DriverState(
            server_time=now,
            shift_state=driver.shift_state,
            shift_no=driver.shift_no,
            position_source=driver.position_source,
            can_send_position=active and driver.position_session_id == actor.auth.id,
            can_claim_position=can_claim(driver, sender, actor.auth.id, now),
            selected_vehicle_id=driver.selected_vehicle_id,
            accepts_offers=driver.accepts_offers,
            has_contact=active and has_contact(now, driver.last_seen_at),
            last_message_no=latest.message_no if latest else None,
            position_status=position_status(
                now, measured_at, latest.accuracy_m if latest else None
            ),
            last_measured_at=measured_at,
            current=jobs.get(AssignmentKind.CURRENT),
            next=jobs.get(AssignmentKind.NEXT),
            offer=current_offer,
        )
