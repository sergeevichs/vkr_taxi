"""М26–М27. Ответ адресата на предложение без повторного вызова OSRM."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.identity import load_actor
from app.auth.tokens import SessionRef
from app.core.errors import ServiceError
from app.core.policy import is_expired
from app.db.commands import Command
from app.dispatch.fleet import load_fleet
from app.dispatch.matching import eligible
from app.dispatch.models import DriverOffer
from app.dispatch.offers import close_offer, finish_offer
from app.dispatch.rules import OfferOutcome
from app.drivers.access import profile_for_user
from app.drivers.models import DriverProfile, Vehicle
from app.orders.changes import transition
from app.orders.events import record_event
from app.orders.locks import lock_car_and_position, lock_orders
from app.orders.models import Assignment, EventType, Order
from app.orders.rules import AssignmentKind, OrderActor, OrderStatus
from app.orders.schemas import Receipt, receipt
from app.users.models import User


class Accepted(Receipt):
    assignment_id: int
    kind: AssignmentKind


class Declined(BaseModel):
    offer_id: int
    outcome: Literal["declined"]


async def _assign(
    session: AsyncSession,
    order: Order,
    offer: DriverOffer,
    user: User,
    vehicle: Vehicle,
    kind: AssignmentKind,
    now: datetime,
) -> Accepted:
    following = kind == AssignmentKind.NEXT
    previous = transition(
        order,
        OrderStatus.WAITING if following else OrderStatus.EN_ROUTE,
        OrderActor.DRIVER,
        now,
    )
    # При высадке между выдачей и согласием прежняя оценка из двух частей неприменима.
    eta = offer.pickup_eta_s if offer.via_dropoff == following else None
    measured = offer.sent_at if eta is not None else None
    job = Assignment(
        order_id=order.id,
        driver_id=offer.driver_id,
        vehicle_id=vehicle.id,
        accepted_offer_id=offer.id,
        kind=kind,
        assigned_at=now,
        current_since=None if following else now,
        driver_name=user.name,
        plate=vehicle.plate,
        make=vehicle.make,
        model=vehicle.model,
        color=vehicle.color,
        initial_eta_s=eta,
        initial_eta_as_of=measured,
        latest_eta_s=eta,
        eta_updated_at=measured,
    )
    session.add(job)
    await session.flush()
    await record_event(
        session,
        order,
        now=now,
        actor_id=user.id,
        event_type=EventType.ASSIGNED,
        from_status=previous,
        offer=offer,
        assignment=job,
        recipients={order.passenger_id, user.id},
    )
    return Accepted(**receipt(order).model_dump(), assignment_id=job.id, kind=job.kind)


async def _answer(
    session: AsyncSession, ref: SessionRef, key: UUID, offer_id: int, accept: bool
) -> Accepted | Declined:
    command = Command(
        ref.user_id,
        "offer.accept" if accept else "offer.decline",
        key,
        {"offer_id": offer_id},
    )
    async with session.begin():
        target = (
            await session.execute(
                select(Order.id, Order.passenger_id)
                .join(DriverOffer, Order.id == DriverOffer.order_id)
                .join(DriverProfile, DriverProfile.id == DriverOffer.driver_id)
                .where(DriverOffer.id == offer_id, DriverProfile.user_id == ref.user_id)
            )
        ).one_or_none()
        actor = await load_actor(
            session, ref, related_user_ids=(target.passenger_id,) if target else ()
        )
        if target is None:
            await actor.checked_time(session)
            raise ServiceError("not_found")
        driver = await profile_for_user(session, ref.user_id, lock=True)
        car, _ = await lock_car_and_position(session, driver)
        order = (await lock_orders(session, {target.id}))[target.id]
        offer = await session.get(
            DriverOffer,
            offer_id,
            with_for_update={"key_share": True},
            populate_existing=True,
        )
        now = await actor.checked_time(session)
        if saved := await command.replay(session):
            return (Accepted if accept else Declined).model_validate(
                saved.response_body
            )
        if offer.outcome != OfferOutcome.PENDING:
            raise ServiceError(
                "offer_expired"
                if offer.outcome == OfferOutcome.EXPIRED
                else "offer_closed"
            )

        candidate = None
        if accept and not is_expired(now, offer.expires_at):
            rows = await load_fleet(session, order_id=order.id, driver_id=driver.id)
            if (
                rows
                and order.status == OrderStatus.SEARCHING
                and order.round_no == offer.round_no
                and order.last_position == offer.position
                and order.dispatcher_reason is None
                and driver.selected_vehicle_id == offer.vehicle_id
            ):
                candidate = eligible(
                    rows[0], order.passenger_id, now, answering_offer_id=offer.id
                )
        if candidate is not None:
            close_offer(offer, now, OfferOutcome.ACCEPTED)
            result = await _assign(
                session, order, offer, actor.user, car, candidate.kind, now
            )
        else:
            outcome = await finish_offer(
                session,
                order,
                offer,
                driver,
                now,
                OfferOutcome.REVOKED if accept else OfferOutcome.DECLINED,
                actor_id=ref.user_id,
            )
            result = (
                Declined(offer_id=offer.id, outcome="declined")
                if outcome == OfferOutcome.DECLINED
                else None
            )
        if result is not None:
            command.save(session, now, 200, result.model_dump(mode="json"))
            return result
    # Сначала зафиксировать истечение либо отзыв, затем вернуть ошибку.
    raise ServiceError(
        "offer_expired" if outcome == OfferOutcome.EXPIRED else "offer_closed"
    )


async def answer(
    session: AsyncSession, ref: SessionRef, key: UUID, offer_id: int, *, accept: bool
) -> Accepted | Declined:
    for _ in range(2):
        try:
            return await _answer(session, ref, key, offer_id, accept)
        except IntegrityError as exc:
            if getattr(exc.orig.__cause__, "constraint_name", None) not in {
                "uq_assignments_active_driver_kind",
                "uq_assignments_active_vehicle_kind",
                "uq_assignments_active_order",
                "uq_assignments_accepted_offer_id",
            }:
                raise
    raise ServiceError("temporarily_unavailable")
