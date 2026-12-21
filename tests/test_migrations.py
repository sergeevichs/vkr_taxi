"""T14-01. Каждая ветка миграции исполняется в выделенной пустой схеме."""

from pathlib import Path

import pytest
from alembic.util import CommandError
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.db_helpers import migrate

OLD = "71d941812b6e"
HEAD = "a5dfd966b78a"
TABLES = {
    "users",
    "otp_challenges",
    "auth_sessions",
    "driver_profiles",
    "vehicles",
    "driver_positions",
    "trip_quotes",
    "orders",
    "driver_offers",
    "assignments",
    "order_events",
    "idempotency_records",
    "outbox_events",
}


@pytest.mark.parametrize("from_template", [False, True])
async def test_empty_upgrade_and_downgrade(
    isolated_engine: AsyncEngine, from_template: bool
) -> None:
    async with isolated_engine.begin() as conn:
        assert await conn.run_sync(lambda c: inspect(c).get_table_names()) == []
        if from_template:
            await conn.run_sync(migrate, OLD)
        await conn.run_sync(migrate)
        assert (
            await conn.scalar(text("SELECT version_num FROM alembic_version")) == HEAD
        )
        tables = await conn.run_sync(lambda c: inspect(c).get_table_names())
        assert set(tables) == TABLES | {"alembic_version"}
        await conn.run_sync(migrate, OLD, downgrade=True)
        assert await conn.scalar(text("SELECT version_num FROM alembic_version")) == OLD
        assert set(await conn.run_sync(lambda c: inspect(c).get_table_names())) == {
            "users",
            "alembic_version",
        }


async def test_legacy_users_require_complete_confirmed_mapping(
    isolated_engine: AsyncEngine, tmp_path: Path
) -> None:
    async with isolated_engine.begin() as conn:
        await conn.run_sync(migrate, OLD)
        await conn.execute(text("INSERT INTO users (name) VALUES ('Анна'), ('Борис')"))
    mapping = tmp_path / "phones.csv"
    option = f"user_phones_file={mapping}"
    for data in (
        None,
        "1,+70000000001",
        "1,+70000000001\n2,+70000000001",
        "1,+70000000001\n1,+70000000002",
        "1,+70000000001\n2,bad",
        "1,+70000000001\n2,+70000000002\n3,+70000000003",
    ):
        options = []
        if data:
            mapping.write_text(f"id,phone\n{data}\n", encoding="utf-8")
            options.append(option)
        with pytest.raises(CommandError):
            async with isolated_engine.begin() as conn:
                await conn.run_sync(migrate, HEAD, *options)
        async with isolated_engine.connect() as conn:
            assert (
                await conn.scalar(text("SELECT version_num FROM alembic_version"))
                == OLD
            )
            rows = await conn.execute(text("SELECT * FROM users ORDER BY id"))
            assert rows.all() == [(1, "Анна"), (2, "Борис")]

    mapping.write_text("id,phone\n2,+70000000002\n1,+70000000001\n", encoding="utf-8")
    async with isolated_engine.begin() as conn:
        await conn.run_sync(migrate, HEAD, option)
        rows = await conn.execute(
            text("SELECT id,name,phone,account_type,is_active FROM users ORDER BY id")
        )
        assert rows.all() == [
            (1, "Анна", "+70000000001", "personal", True),
            (2, "Борис", "+70000000002", "personal", True),
        ]
