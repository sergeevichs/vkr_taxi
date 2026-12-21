"""T15-01. Повторный запуск и граница учебной БД."""

import pytest
from sqlalchemy import func, make_url, select

from app.drivers.models import DriverProfile, Vehicle
from app.users.models import User
from scripts.prepare_demo import check_target, migrate, seed

TARGET = make_url("postgresql+asyncpg://taxi_demo@db:5432/kasimov_demo")


@pytest.mark.parametrize(
    "change",
    [
        {"host": "localhost"},
        {"database": "app_test_db"},
        {"port": 5434},
        {"username": "app"},
        {"query": {"host": "localhost"}},
    ],
)
def test_stand_only_accepts_its_own_database(change):
    check_target(TARGET)
    with pytest.raises(RuntimeError, match="выделенная база"):
        check_target(TARGET.set(**change))


async def test_real_test_database_is_refused_before_migration(isolated_engine):
    async with isolated_engine.connect() as conn:
        with pytest.raises(RuntimeError, match="База или роль"):
            await conn.run_sync(migrate)


async def test_second_start_preserves_vehicle_and_shift(test_session_factory):
    async with test_session_factory() as session:
        async with session.begin():
            await seed(session)
        async with session.begin():
            driver = (await session.scalars(select(DriverProfile))).one()
            vehicle = (await session.scalars(select(Vehicle))).one()
            assert driver.selected_vehicle_id == vehicle.id
            assert driver.review_status == vehicle.review_status == "approved"
            assert vehicle.driver_id == driver.id
            assert vehicle.plate == "А001АА62"
            dispatcher = await session.get(User, driver.reviewed_by)
            assert dispatcher.id == vehicle.reviewed_by
            assert dispatcher.account_type == "dispatcher"
            driver.shift_no = 3
            vehicle.is_serviceable = False
        async with session.begin():
            await seed(session)
        session.expire_all()
        assert await session.scalar(select(func.count()).select_from(User)) == 4
        assert (await session.scalars(select(DriverProfile.shift_no))).all() == [3]
        assert (await session.scalars(select(Vehicle.is_serviceable))).all() == [False]


@pytest.mark.parametrize("phone", ["+70000000011", "+70000000003"])
async def test_seed_does_not_promote_existing_accounts(test_session_factory, phone):
    async with test_session_factory() as session:
        async with session.begin():
            session.add(User(name="Пассажир", phone=phone))
        with pytest.raises(RuntimeError):
            async with session.begin():
                await seed(session)
        assert (await session.scalars(select(User.account_type))).all() == ["personal"]
        assert await session.scalar(select(DriverProfile)) is None
