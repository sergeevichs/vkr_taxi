from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.identity import load_actor
from app.auth.tokens import SessionRef
from app.core.errors import ServiceError
from app.db.commands import Command
from app.drivers.access import (
    load_driver,
    owned_vehicle,
    profile_for_user,
    require_approved,
    require_available,
    require_closed,
)
from app.drivers.models import DriverProfile, ReviewFields, Vehicle
from app.drivers.rules import ReviewStatus
from app.drivers.schemas import (
    MyProfile,
    Profile,
    ProfileSubmission,
    Review,
    VehicleInfo,
    VehicleList,
    VehicleSubmission,
)


def profile_info(driver: DriverProfile, name: str) -> Profile:
    return Profile(
        driver_id=driver.id,
        name=name,
        selected_vehicle_id=driver.selected_vehicle_id,
        **Review.model_validate(driver).model_dump(),
    )


def _resubmit(application: ReviewFields) -> None:
    if application.review_status != ReviewStatus.REJECTED:
        raise ServiceError("review_conflict")
    application.submission_no += 1
    application.review_status = ReviewStatus.PENDING
    application.reviewed_by = None
    application.reviewed_at = None
    application.rejection_reason = None


async def get_profile(session: AsyncSession, ref: SessionRef) -> MyProfile:
    async with session.begin():
        actor = await load_actor(session, ref)
        await actor.checked_time(session)
        driver = await profile_for_user(session, actor.user.id)
        return MyProfile(
            profile=profile_info(driver, actor.user.name) if driver else None
        )


async def submit_profile(
    session: AsyncSession, ref: SessionRef, key: UUID, data: ProfileSubmission
) -> Profile:
    async with session.begin():
        actor = await load_actor(session, ref)
        driver = await profile_for_user(session, actor.user.id, lock=True)
        now = await actor.checked_time(session)
        command = Command(actor.user.id, "profile.submit", key, data.model_dump())
        if saved := await command.replay(session):
            return Profile.model_validate(saved.response_body)
        if driver is None:
            driver = DriverProfile(user_id=actor.user.id)
            session.add(driver)
        else:
            _resubmit(driver)
        actor.user.name = data.name
        await session.flush()
        result = profile_info(driver, actor.user.name)
        command.save(session, now, 200, result.model_dump(mode="json"))
        return result


async def list_vehicles(session: AsyncSession, ref: SessionRef) -> VehicleList:
    async with session.begin():
        actor, driver = await load_driver(session, ref)
        await actor.checked_time(session)
        cars = await session.scalars(
            select(Vehicle)
            .where(Vehicle.driver_id == driver.id)
            .order_by(Vehicle.id)
            .execution_options(populate_existing=True)
        )
        return VehicleList(
            items=[VehicleInfo.model_validate(vehicle) for vehicle in cars]
        )


async def submit_vehicle(
    session: AsyncSession,
    ref: SessionRef,
    key: UUID,
    data: VehicleSubmission,
    vehicle_id: int | None = None,
) -> VehicleInfo:
    # Разные владельцы могут одновременно подать один номер. После отката
    # проверяем ключ, права и фактическую занятость номера в новой транзакции.
    for _ in range(2):
        try:
            return await _submit_vehicle_once(session, ref, key, data, vehicle_id)
        except IntegrityError as error:
            cause = error.orig.__cause__
            if getattr(cause, "constraint_name", None) != "uq_vehicles_plate":
                raise
    raise ServiceError("vehicle_unavailable") from None


async def _submit_vehicle_once(
    session: AsyncSession,
    ref: SessionRef,
    key: UUID,
    data: VehicleSubmission,
    vehicle_id: int | None,
) -> VehicleInfo:
    async with session.begin():
        actor, driver = await load_driver(session, ref)
        vehicle = None
        if vehicle_id is not None:
            vehicle = await owned_vehicle(session, driver.id, vehicle_id)
        now = await actor.checked_time(session)
        if vehicle_id is not None and vehicle is None:
            raise ServiceError("not_found")
        operation = "vehicle.create" if vehicle_id is None else "vehicle.resubmit"
        command = Command(
            actor.user.id,
            operation,
            key,
            {"vehicle_id": vehicle_id, **data.model_dump()},
        )
        if saved := await command.replay(session):
            return VehicleInfo.model_validate(saved.response_body)
        occupied = await session.scalar(
            select(Vehicle.id).where(Vehicle.plate == data.plate)
        )
        if occupied is not None and occupied != vehicle_id:
            raise ServiceError("vehicle_unavailable")
        if vehicle is None:
            vehicle = Vehicle(driver_id=driver.id)
            session.add(vehicle)
        else:
            require_closed(driver)
            _resubmit(vehicle)
        vehicle.plate = data.plate
        vehicle.make = data.make
        vehicle.model = data.model
        vehicle.color = data.color
        await session.flush()
        result = VehicleInfo.model_validate(vehicle)
        command.save(
            session,
            now,
            201 if vehicle_id is None else 200,
            result.model_dump(mode="json"),
        )
        return result


async def select_vehicle(
    session: AsyncSession, ref: SessionRef, key: UUID, vehicle_id: int
) -> Profile:
    async with session.begin():
        actor, driver = await load_driver(session, ref)
        vehicle = await owned_vehicle(session, driver.id, vehicle_id)
        now = await actor.checked_time(session)
        if vehicle is None:
            raise ServiceError("not_found")
        command = Command(
            actor.user.id, "vehicle.select", key, {"vehicle_id": vehicle_id}
        )
        if saved := await command.replay(session):
            return Profile.model_validate(saved.response_body)
        require_closed(driver)
        require_approved(driver)
        require_available(vehicle)
        driver.selected_vehicle_id = vehicle.id
        result = profile_info(driver, actor.user.name)
        command.save(session, now, 200, result.model_dump(mode="json"))
        return result


def set_serviceability(vehicle: Vehicle, is_serviceable: bool) -> None:
    if vehicle.is_serviceable != is_serviceable:
        vehicle.is_serviceable = is_serviceable
        vehicle.service_version += 1
