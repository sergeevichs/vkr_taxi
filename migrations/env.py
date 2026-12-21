import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection, make_url
from sqlalchemy.ext.asyncio import create_async_engine

import app.db.models  # noqa: F401
from app.core.config import settings
from app.db.base import Base
from app.db.testing import check_test_connection, get_test_database_url

# Alembic Config содержит настройки из alembic.ini.
config = context.config
test_mode = "test" in context.get_x_argument()
if test_mode and get_test_database_url() != make_url(str(settings.database_url)):
    raise RuntimeError("Настройки Alembic отличаются от тестового подключения")

# Используем стандартную конфигурацию логирования Alembic.
if config.config_file_name is not None and "connection" not in config.attributes:
    fileConfig(config.config_file_name)

# Метаданные всех зарегистрированных ORM-моделей.
target_metadata = Base.metadata


def run_migrations_offline() -> None:
    """Генерация SQL без подключения к базе данных."""
    # конфигурация среды исполнения миграции
    context.configure(
        url=str(settings.database_url),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        compare_server_default=False,
    )

    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    """Выполнение миграций через синхронный интерфейс Alembic."""

    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        compare_server_default=False,
    )

    with context.begin_transaction():
        if test_mode:
            check_test_connection(connection)
        context.run_migrations()


async def run_async_migrations() -> None:
    """Создание async engine и выполнение миграций."""

    connectable = create_async_engine(
        str(settings.database_url),
        poolclass=pool.NullPool,
    )

    try:
        async with connectable.connect() as connection:
            await connection.run_sync(do_run_migrations)
    finally:
        await connectable.dispose()


def run_migrations_online() -> None:
    """Запуск асинхронной миграционной среды."""

    connection = config.attributes.get("connection")
    if connection is None:
        asyncio.run(run_async_migrations())
    else:
        do_run_migrations(connection)


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
