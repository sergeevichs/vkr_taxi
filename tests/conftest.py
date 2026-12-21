from collections.abc import AsyncIterator
from uuid import uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.db.testing import check_test_connection, get_test_database_url
from tests.db_helpers import migrate


@pytest.fixture(scope="session")
def test_database_url() -> URL:
    return get_test_database_url()


@pytest_asyncio.fixture
async def isolated_engine(test_database_url: URL) -> AsyncIterator[AsyncEngine]:
    """Чистая схема только этого теста для миграций и настоящих commit."""
    schema = f"test_{uuid4().hex}"
    engine = create_async_engine(
        test_database_url,
        connect_args={
            "server_settings": {
                "search_path": schema,
                "lock_timeout": "5s",
                "statement_timeout": "10s",
            }
        },
    )
    try:
        async with engine.begin() as connection:
            await connection.run_sync(check_test_connection)
            await connection.exec_driver_sql(f"CREATE SCHEMA {schema}")
        try:
            yield engine
        finally:
            async with engine.begin() as connection:
                await connection.run_sync(check_test_connection)
                await connection.exec_driver_sql(f"DROP SCHEMA {schema} CASCADE")
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def independent_sessions(
    isolated_engine: AsyncEngine,
) -> async_sessionmaker[AsyncSession]:
    async with isolated_engine.begin() as connection:
        await connection.run_sync(migrate)
    return async_sessionmaker(isolated_engine, expire_on_commit=False)


@pytest_asyncio.fixture
async def test_session_factory(
    test_database_url: URL,
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(test_database_url)

    try:
        async with engine.connect() as connection:
            transaction = await connection.begin()

            try:
                await connection.run_sync(check_test_connection)
                yield async_sessionmaker(
                    bind=connection,
                    expire_on_commit=False,
                    join_transaction_mode="create_savepoint",
                )
            finally:
                await transaction.rollback()
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def client(
    test_session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncClient]:
    from app.db.session import get_session
    from app.main import app

    async def override_get_session() -> AsyncIterator[AsyncSession]:
        async with test_session_factory() as session:
            yield session

    app.dependency_overrides[get_session] = override_get_session

    try:
        transport = ASGITransport(app=app)

        async with AsyncClient(
            transport=transport,
            base_url="http://testserver",
        ) as async_client:
            yield async_client
    finally:
        app.dependency_overrides.pop(get_session, None)


@pytest_asyncio.fixture
async def session(
    test_session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    async with test_session_factory() as session:
        yield session


@pytest.fixture
def demo_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    from secrets import token_urlsafe

    from pydantic import SecretStr

    from app.core.config import settings

    monkeypatch.setattr(settings, "auth_secret", SecretStr(token_urlsafe(32)))
    monkeypatch.setattr(
        settings, "demo_otp_phones", frozenset(f"+7{i:010d}" for i in range(1, 21))
    )


@pytest_asyncio.fixture
async def contenders(isolated_engine: AsyncEngine, independent_sessions):
    """Два исполнителя и отдельный наблюдатель с гарантированно разными PID."""
    from contextlib import AsyncExitStack

    from sqlalchemy import text

    async with AsyncExitStack() as stack:
        sessions = []
        pids = []
        for _ in range(3):
            connection = await stack.enter_async_context(isolated_engine.connect())
            pids.append(await connection.scalar(text("SELECT pg_backend_pid()")))
            await connection.rollback()
            sessions.append(
                await stack.enter_async_context(
                    independent_sessions(
                        bind=connection, join_transaction_mode="create_savepoint"
                    )
                )
            )
        assert len(set(pids)) == 3
        yield sessions, pids


async def _attempt(command, session):
    from app.core.errors import ServiceError

    try:
        return await command(session)
    except ServiceError as error:
        return error.code


@pytest.fixture
def race(contenders):
    import asyncio

    (a, b, observer), _ = contenders

    async def run(first, second):
        ready = asyncio.Barrier(2)

        async def execute(command, session):
            await ready.wait()
            return await _attempt(command, session)

        async with asyncio.timeout(12), asyncio.TaskGroup() as group:
            left = group.create_task(execute(first, a))
            right = group.create_task(execute(second, b))
        return left.result(), right.result()

    return run, observer


@pytest.fixture
def ordered(contenders):
    """Сохранить блокировки первого исполнителя до подтверждённого ожидания второго."""
    import asyncio

    from sqlalchemy import text

    (a, b, observer), (holder, waiter, _) = contenders

    async def run(first, second, *, rollback=False, before_release=None):
        async with asyncio.timeout(12), a.bind.begin() as outer:
            result = await first(a)
            task = asyncio.create_task(_attempt(second, b))
            try:
                while not task.done():
                    if await observer.scalar(
                        text("SELECT :holder=ANY(pg_blocking_pids(:waiter))"),
                        {"holder": holder, "waiter": waiter},
                    ):
                        break
                    await asyncio.sleep(0.01)
                else:
                    await task
                    pytest.fail("Второй исполнитель не дождался блокировки первого")
                if before_release:
                    before_release()
                if rollback:
                    await outer.rollback()
                else:
                    await outer.commit()
                return result, await task
            finally:
                if not task.done():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    return run, observer


@pytest.fixture
def clock(monkeypatch):
    from types import SimpleNamespace

    from app.auth import identity, service
    from app.db import clock as db_clock
    from tests.factories import MOMENT

    clock = SimpleNamespace(now=MOMENT)

    async def db_time(session):
        return clock.now

    monkeypatch.setattr(db_clock, "database_time", db_time)
    monkeypatch.setattr(identity, "database_time", db_time)
    monkeypatch.setattr(service, "database_time", db_time)
    return clock


@pytest.fixture
def roads():
    from app.main import app
    from app.orders.router import get_router
    from tests.order_helpers import fake_router

    router = fake_router()
    app.dependency_overrides[get_router] = lambda: router
    try:
        yield router
    finally:
        app.dependency_overrides.pop(get_router, None)


@pytest_asyncio.fixture
async def crew(client, test_session_factory, clock, demo_auth):
    from tests.dispatch_helpers import setup_crew

    return await setup_crew(client, test_session_factory, clock)
