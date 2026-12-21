"""Согласованный состав обязательств водителя для команд М28–М32 и Д11."""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.identity import Actor, load_actor
from app.auth.tokens import SessionRef
from app.core.errors import ServiceError
from app.dispatch.models import DriverOffer
from app.dispatch.offers import finish_offer
from app.dispatch.rules import OfferOutcome
from app.drivers.access import current_position, profile_for_user
from app.drivers.models import DriverPosition, DriverProfile, Vehicle
from app.orders.locks import lock_car_and_position, lock_orders
from app.orders.models import Assignment, Order
from app.orders.rules import AssignmentKind
from app.users.models import AccountType


@dataclass
class Work:
    driver: DriverProfile
    vehicle: Vehicle | None
    position: DriverPosition | None
    orders: dict[int, Order]
    current: Assignment | None
    following: Assignment | None
    offer: DriverOffer | None

    async def revoke(self, session: AsyncSession, now: datetime, actor_id: int) -> None:
        if self.offer:
            await finish_offer(
                session,
                self.orders[self.offer.order_id],
                self.offer,
                self.driver,
                now,
                OfferOutcome.REVOKED,
                actor_id=actor_id,
            )


async def _links(session: AsyncSession, user_id: int) -> dict[int, int]:
    driver = (
        select(DriverProfile.id)
        .where(DriverProfile.user_id == user_id)
        .scalar_subquery()
    )
    ids = union_all(
        select(Assignment.order_id).where(
            Assignment.driver_id == driver, Assignment.ended_at.is_(None)
        ),
        select(DriverOffer.order_id).where(
            DriverOffer.driver_id == driver, DriverOffer.outcome == OfferOutcome.PENDING
        ),
    )
    return dict(
        (
            await session.execute(
                select(Order.id, Order.passenger_id).where(Order.id.in_(ids))
            )
        ).all()
    )


async def lock_work(
    session: AsyncSession,
    ref: SessionRef,
    driver_user_id: int,
    *,
    role: AccountType = AccountType.PERSONAL,
) -> tuple[Actor, Work] | None:
    """Если состав изменился, вызывающий сервис заново начинает транзакцию с users."""
    links = await _links(session, driver_user_id)
    actor = await load_actor(
        session,
        ref,
        account_type=role,
        related_user_ids=(driver_user_id, *links.values()),
    )
    driver = await profile_for_user(session, driver_user_id, lock=True)
    if driver is None:
        await actor.checked_time(session)
        raise ServiceError("not_found")
    if links != await _links(session, driver_user_id):
        return None
    vehicle, point = await lock_car_and_position(session, driver)
    orders = await lock_orders(session, set(links))
    offer = await session.scalar(
        select(DriverOffer)
        .where(
            DriverOffer.driver_id == driver.id,
            DriverOffer.outcome == OfferOutcome.PENDING,
        )
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    jobs = await session.scalars(
        select(Assignment)
        .where(Assignment.driver_id == driver.id, Assignment.ended_at.is_(None))
        .order_by(Assignment.id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    slots = {job.kind: job for job in jobs}
    return actor, Work(
        driver,
        vehicle,
        current_position(driver, point),
        orders,
        slots.get(AssignmentKind.CURRENT),
        slots.get(AssignmentKind.NEXT),
        offer,
    )
