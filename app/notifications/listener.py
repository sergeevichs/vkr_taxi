"""Одно выделенное соединение LISTEN на процесс API, отдельная очередь на сокет."""

import asyncio
import logging
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager

import asyncpg
from sqlalchemy import make_url, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.config import settings
from app.core.policy import WORKER_INTERVAL_S
from app.notifications.models import OutboxEvent
from app.notifications.publish import CHANNEL

logger = logging.getLogger(__name__)
type Inbox = asyncio.Queue[int | None]


class Hub:
    def __init__(self, factory: async_sessionmaker):
        self.factory = factory
        self.clients: dict[int, set[Inbox]] = {}

    @contextmanager
    def subscribe(self, user_id: int) -> Iterator[Inbox]:
        inbox = asyncio.Queue(maxsize=32)
        clients = self.clients.setdefault(user_id, set())
        clients.add(inbox)
        try:
            yield inbox
        finally:
            clients.remove(inbox)
            if not clients:
                del self.clients[user_id]

    def _send(self, user_id: int, row_id: int | None) -> None:
        for inbox in self.clients.get(user_id, ()):
            if inbox.full():
                # Отставший клиент перечитает актуальный снимок по HTTP.
                while not inbox.empty():
                    inbox.get_nowait()
                inbox.put_nowait(None)
            else:
                inbox.put_nowait(row_id)

    async def dispatch(self, row_id: int) -> None:
        if not self.clients:
            return
        async with self.factory() as session:
            user_id = await session.scalar(
                select(OutboxEvent.recipient_id).where(
                    OutboxEvent.id == row_id, OutboxEvent.published_at.is_not(None)
                )
            )
        if user_id is not None:
            self._send(user_id, row_id)

    async def listen(self, started: asyncio.Event) -> None:
        dsn = make_url(str(settings.database_url)).set(drivername="postgresql")
        while True:
            connection = None
            try:
                queue = asyncio.Queue()

                def notified(_conn, _pid, _channel, payload, inbox=queue):
                    if payload.isascii() and payload.isdecimal() and len(payload) <= 10:
                        inbox.put_nowait(int(payload))

                connection = await asyncpg.connect(
                    dsn.render_as_string(hide_password=False),
                    timeout=5,
                    server_settings={"application_name": "taxi_listener"},
                )
                connection.add_termination_listener(
                    lambda _, inbox=queue: inbox.put_nowait(None)
                )
                await connection.add_listener(CHANNEL, notified)
                if started.is_set():
                    for user_id in self.clients:
                        self._send(user_id, None)
                started.set()
                while (row_id := await queue.get()) is not None:
                    await self.dispatch(row_id)
            except Exception as exc:
                logger.warning("Повтор подключения LISTEN (%s)", type(exc).__name__)
                started.set()
            finally:
                if connection is not None:
                    connection.terminate()
            await asyncio.sleep(WORKER_INTERVAL_S)


@asynccontextmanager
async def listening(factory: async_sessionmaker) -> AsyncIterator[Hub]:
    hub = Hub(factory)
    started = asyncio.Event()
    async with asyncio.TaskGroup() as tasks:
        listener = tasks.create_task(hub.listen(started))
        try:
            await started.wait()
            yield hub
        finally:
            listener.cancel()
