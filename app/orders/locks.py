"""Короткие блокировки S09. При обходе нескольких строк соблюдаем порядок PK."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.drivers.access import owned_vehicle
from app.drivers.models import DriverPosition, DriverProfile, Vehicle
from app.orders.models import Order


async def lock_profiles(
    session: AsyncSession, user_ids: set[int]
) -> dict[int, DriverProfile]:
    statement = (
        select(DriverProfile)
        .where(DriverProfile.user_id.in_(user_ids))
        .order_by(DriverProfile.id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    return {p.user_id: p for p in await session.scalars(statement)}


async def lock_car_and_position(
    session: AsyncSession, driver: DriverProfile
) -> tuple[Vehicle | None, DriverPosition | None]:
    car = None
    if driver.selected_vehicle_id is not None:
        car = await owned_vehicle(session, driver.id, driver.selected_vehicle_id)
    position = await session.get(
        DriverPosition,
        driver.id,
        populate_existing=True,
        with_for_update={"key_share": True},
    )
    return car, position


async def lock_orders(session: AsyncSession, ids: set[int]) -> dict[int, Order]:
    query = (
        select(Order)
        .where(Order.id.in_(ids))
        .order_by(Order.id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    return {order.id: order for order in await session.scalars(query)}
