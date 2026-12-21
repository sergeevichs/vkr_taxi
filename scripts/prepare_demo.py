"""Миграции и начальные данные только для выделенного стенда Compose."""

import asyncio

from alembic import command
from alembic.config import Config
from sqlalchemy import URL, Connection, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.clock import database_time
from app.db.session import engine
from app.drivers.access import profile_for_user
from app.drivers.models import DriverProfile, Vehicle
from app.drivers.rules import ReviewStatus
from app.drivers.schemas import VehicleSubmission
from app.geo.catalog import get_catalog
from app.geo.osrm import open_router
from app.users.models import AccountType, User

PASSENGER = "+70000000001"
SECOND = "+70000000002"
DRIVER = "+70000000003"
DISPATCHER = "+70000000011"
ACCOUNTS = {
    PASSENGER: "Пассажир",
    SECOND: "Второй пассажир",
    DRIVER: "Водитель",
    DISPATCHER: "Диспетчер",
}


def check_target(url: URL) -> None:
    if (
        url.drivername != "postgresql+asyncpg"
        or url.host != "db"
        or url.port != 5432
        or url.database != "kasimov_demo"
        or url.username != "taxi_demo"
        or url.query
    ):
        raise RuntimeError("Нужна выделенная база учебного стенда.")


def migrate(connection: Connection) -> None:
    actual = connection.exec_driver_sql("SELECT current_database(), current_user").one()
    if actual != ("kasimov_demo", "taxi_demo"):
        raise RuntimeError("База или роль не соответствует учебному стенду.")
    config = Config("alembic.ini")
    config.attributes["connection"] = connection
    command.upgrade(config, "head")
    command.check(config)


async def seed(session: AsyncSession) -> None:
    """Первый запуск создаёт допуски. Повторный никогда не меняет чужие решения."""
    users = {}
    new_driver = False
    for phone, name in ACCOUNTS.items():
        role = AccountType.DISPATCHER if phone == DISPATCHER else AccountType.PERSONAL
        user = await session.scalar(select(User).where(User.phone == phone))
        if user is None:
            if phone == DRIVER:
                new_driver = True
            user = User(phone=phone, name=name, account_type=role)
            session.add(user)
        elif user.account_type != role or not user.is_active:
            raise RuntimeError("Конфликт роли или отключённая запись стенда.")
        users[phone] = user

    await session.flush()
    driver = await profile_for_user(session, users[DRIVER].id)
    car = VehicleSubmission(
        plate="А001АА62", make="Lada", model="Granta", color="Белый"
    )
    existing = await session.scalar(select(Vehicle).where(Vehicle.plate == car.plate))
    if existing is not None:
        if driver is None or existing.driver_id != driver.id:
            raise RuntimeError("Номер машины уже принадлежит другому водителю.")
        return
    if not new_driver:
        raise RuntimeError("У существующего водителя нет штатной машины стенда.")

    review = dict(
        review_status=ReviewStatus.APPROVED,
        reviewed_by=users[DISPATCHER].id,
        reviewed_at=await database_time(session),
    )
    driver = DriverProfile(user_id=users[DRIVER].id, **review)
    session.add(driver)
    await session.flush()
    vehicle = Vehicle(driver_id=driver.id, **car.model_dump(), **review)
    session.add(vehicle)
    await session.flush()
    driver.selected_vehicle_id = vehicle.id


async def prepare() -> None:
    check_target(engine.url)
    if (
        not settings.demo_simulator
        or not settings.auth_secret
        or not ACCOUNTS.keys() <= settings.demo_otp_phones
    ):
        raise RuntimeError("Проверьте параметры учебного стенда.")

    catalog = get_catalog()
    museum = catalog.places["sobornaya-13b"].point.coordinates
    station = catalog.places["sovetskaya-134"].point.coordinates
    async with open_router() as roads:
        for start, end in [(museum, station), (station, museum)]:
            route = await roads.trip(start, end)
            print(f"Маршрут проверен. {route.distance} м, {route.duration} с.")
    try:
        async with engine.begin() as connection:
            await connection.run_sync(migrate)
            async with AsyncSession(connection) as session, session.begin():
                await seed(session)
    finally:
        await engine.dispose()
    print(f"База стенда готова. Каталог {catalog.version[:12]}.")


if __name__ == "__main__":
    asyncio.run(prepare())
