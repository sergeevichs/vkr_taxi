from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.dispatch.models import DriverOffer
from app.dispatch.rules import OfferOutcome
from app.orders.models import Assignment, Order
from app.orders.rules import ACTIVE_STATUSES


async def active_order_id(session: AsyncSession, user_id: int) -> int | None:
    return await session.scalar(
        select(Order.id).where(
            Order.passenger_id == user_id, Order.status.in_(ACTIVE_STATUSES)
        )
    )


def active_assignments(driver_id, *, vehicle_id=None):
    query = select(Assignment.id).where(
        Assignment.driver_id == driver_id, Assignment.ended_at.is_(None)
    )
    if vehicle_id is not None:
        query = query.where(Assignment.vehicle_id == vehicle_id)
    return query


async def has_assignment(
    session: AsyncSession, driver_id: int, *, vehicle_id: int | None = None
) -> bool:
    query = active_assignments(driver_id, vehicle_id=vehicle_id)
    return await session.scalar(query.limit(1)) is not None


def pending_offers(driver_id):
    return select(DriverOffer).where(
        DriverOffer.driver_id == driver_id,
        DriverOffer.outcome == OfferOutcome.PENDING,
    )


async def pending_offer(session: AsyncSession, driver_id: int) -> DriverOffer | None:
    return await session.scalar(
        pending_offers(driver_id).execution_options(populate_existing=True)
    )
