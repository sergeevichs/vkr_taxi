"""Принадлежность профиля и машины. Сначала блокируется пользователь."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.identity import Actor, load_actor
from app.auth.tokens import SessionRef
from app.core.errors import ServiceError
from app.drivers.models import DriverPosition, DriverProfile, Vehicle
from app.drivers.rules import ReviewStatus, ShiftState, vehicle_available


async def profile_for_user(
    session: AsyncSession, user_id: int, *, lock: bool = False
) -> DriverProfile | None:
    query = select(DriverProfile).where(DriverProfile.user_id == user_id)
    if lock:
        query = query.with_for_update(key_share=True)
    return await session.scalar(query.execution_options(populate_existing=True))


async def load_driver(
    session: AsyncSession, ref: SessionRef
) -> tuple[Actor, DriverProfile]:
    actor = await load_actor(session, ref)
    profile = await profile_for_user(session, actor.user.id, lock=True)
    if profile is None:
        await actor.checked_time(session)
        raise ServiceError("role_forbidden")
    return actor, profile


async def owned_vehicle(
    session: AsyncSession, driver_id: int, vehicle_id: int
) -> Vehicle | None:
    return await session.scalar(
        select(Vehicle)
        .where(Vehicle.id == vehicle_id, Vehicle.driver_id == driver_id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )


def require_closed(driver: DriverProfile) -> None:
    if driver.shift_state != ShiftState.CLOSED:
        raise ServiceError("shift_conflict")


def require_approved(driver: DriverProfile) -> None:
    if driver.review_status != ReviewStatus.APPROVED:
        raise ServiceError("role_forbidden")


def require_available(vehicle: Vehicle | None) -> None:
    if vehicle is None or not vehicle_available(
        vehicle.review_status, vehicle.is_serviceable
    ):
        raise ServiceError("vehicle_unavailable")


def current_position(
    driver: DriverProfile, position: DriverPosition | None
) -> DriverPosition | None:
    if (
        driver.shift_state == ShiftState.CLOSED
        or position is None
        or position.shift_no != driver.shift_no
        or position.source != driver.position_source
    ):
        return None
    return position
