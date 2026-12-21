"""T09-04, T09-06–07. Настоящие транзакции и LISTEN, сокет через ASGI."""

import asyncio
import json
from contextlib import asynccontextmanager
from datetime import timedelta

import asyncpg
import pytest
from fastapi import FastAPI
from sqlalchemy import event, func, select

from app.auth.models import AuthSession
from app.auth.service import logout
from app.auth.tokens import mobile_tokens, read_access
from app.drivers.state import driver_state
from app.notifications import publish
from app.notifications.listener import Hub, listening
from app.notifications.models import OutboxEvent
from app.notifications.router import router, signal_for
from app.orders.models import Order, OrderEvent
from tests.factories import MOMENT, add_session, add_user
from tests.transaction_helpers import book, breakdown, driver_ref, offer, pair

pytestmark = pytest.mark.usefixtures("demo_auth", "clock")


async def drain(factory):
    while await publish.publish_one(factory):
        pass


async def test_failure_after_notify_rolls_back_retries_one_row(
    independent_sessions, clock, monkeypatch
):
    factory = independent_sessions
    async with factory.begin() as s:
        await driver_ref(s, 3)
    oid, _ = await book(factory, 1)
    original = publish._notify

    async def crash(session, row_id):
        await original(session, row_id)
        raise ConnectionError

    async with listening(factory) as hub:
        async with factory() as s:
            user = (await s.get(Order, oid)).passenger_id
        with hub.subscribe(user) as inbox:
            with monkeypatch.context() as patch:
                patch.setattr(publish, "_notify", crash)
                for attempt, seconds in enumerate([1, 2, 5, 15, 15], start=1):
                    async with factory() as s:
                        assert await publish.publish_one(factory)
                        assert not await publish.publish_one(factory)
                        row = (await s.scalars(select(OutboxEvent))).one()
                        assert row.published_at is None and row.attempts == attempt
                        assert row.next_attempt_at == clock.now + timedelta(
                            seconds=seconds
                        )
                        clock.now = row.next_attempt_at
            assert inbox.empty()
            await drain(factory)
            assert await asyncio.wait_for(inbox.get(), 3) == row.id
            async with factory() as s:
                row = (await s.scalars(select(OutboxEvent))).one()
                assert row.published_at == clock.now and row.attempts == 6
                assert row.next_attempt_at is None
                assert (await s.get(Order, oid)).version == 1


async def test_lost_commit_confirmation(independent_sessions, monkeypatch):
    factory = independent_sessions
    async with factory.begin() as s:
        await driver_ref(s, 3)
    await book(factory, 1)

    notify = publish._notify

    async def crash(s, row_id):
        await notify(s, row_id)

        @event.listens_for(s.sync_session, "after_commit", once=True)
        def lost(_):
            raise ConnectionError

    monkeypatch.setattr(publish, "_notify", crash)
    assert await publish.publish_one(factory)
    assert not await publish.publish_one(factory)

    async with factory() as s:
        row = (await s.scalars(select(OutboxEvent))).one()
        assert row.attempts == 1 and row.next_attempt_at is None
        assert row.published_at == MOMENT


@asynccontextmanager
async def socket(hub, token=None, *, query=b"", duplicate=False):
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.state.hub = hub
    inbound, outbound = asyncio.Queue(), asyncio.Queue()
    headers = [(b"authorization", f"Bearer {token}".encode())] if token else []
    scope = {
        "type": "websocket",
        "scheme": "wss",
        "path": "/api/v1/ws",
        "query_string": query,
        "headers": headers * (2 if duplicate else 1),
    }
    await inbound.put({"type": "websocket.connect"})
    task = asyncio.create_task(app(scope, inbound.get, outbound.put))
    try:
        async with asyncio.timeout(6):
            yield inbound, outbound
    finally:
        await inbound.put({"type": "websocket.disconnect", "code": 1000})
        await asyncio.wait_for(task, 3)


def access(auth):
    return mobile_tokens(auth, "test", MOMENT).access_token


async def test_socket_requires_personal_session_and_no_query(independent_sessions):
    factory = independent_sessions
    async with factory.begin() as s:
        user = await add_user(s, 1)
        token = access(await add_session(s, user.id))
        staff = await add_user(s, 10, dispatcher=True)
        staff_token = access(await add_session(s, staff.id))
    hub = Hub(factory)
    for value, kwargs in [
        (None, {}),
        ("invalid", {}),
        (staff_token, {}),
        (token, {"query": b"subscribe=42"}),
        (token, {"duplicate": True}),
    ]:
        async with socket(hub, value, **kwargs) as (_, received):
            assert (await received.get())["type"] == "websocket.close"
    async with socket(hub, token) as (send, received):
        assert (await received.get())["type"] == "websocket.accept"
        await send.put({"type": "websocket.receive", "text": "subscribe 42"})
        assert (await received.get())["code"] == 1008
    assert not hub.clients


@pytest.mark.parametrize("expire", [False, True])
async def test_own_sockets_and_revocation(independent_sessions, clock, expire):
    factory = independent_sessions
    async with factory.begin() as s:
        driver = await driver_ref(s, 3)
        first = access(await s.get(AuthSession, driver.session_id))
        second = access(await add_session(s, driver.user_id))
        other = access(await add_session(s, (await add_user(s, 4)).id))
    async with (
        listening(factory) as hub,
        socket(hub, first) as (_, a),
        socket(hub, second) as (_, b),
        socket(hub, other) as (_, c),
    ):
        for stream in (a, b, c):
            assert (await stream.get())["type"] == "websocket.accept"
        oid, withdraw, sent = await offer(factory, 1)
        await drain(factory)
        payload = json.loads((await a.get())["text"])
        assert payload == json.loads((await b.get())["text"])
        assert set(payload) == {
            "type",
            "event_id",
            "order_id",
            "offer_id",
            "version",
            "occurred_at",
        }
        assert payload["type"] == "offer.changed" and payload["version"] == 2
        assert payload["offer_id"] == sent and payload["order_id"] == oid
        assert c.empty()
        if expire:
            clock.now += timedelta(minutes=15)
            for stream in (a, b, c):
                assert (await stream.get())["code"] == 1008
        else:
            async with factory() as s:
                await logout(s, read_access(first))
                await withdraw(s)
            await drain(factory)
            assert (await a.get())["code"] == 1008
            assert json.loads((await b.get())["text"])["version"] == 3
            assert c.empty()
    assert not hub.clients


async def test_listener_loss_while_socket_alive(independent_sessions, monkeypatch):
    factory = independent_sessions
    connect = asyncpg.connect
    listeners = []
    resume = asyncio.Event()

    async def controlled(*args, **kwargs):
        dedicated = (
            kwargs.get("server_settings", {}).get("application_name") == "taxi_listener"
        )
        if dedicated and listeners:
            await resume.wait()
        connection = await connect(*args, **kwargs)
        if dedicated:
            listeners.append(connection)
        return connection

    monkeypatch.setattr(asyncpg, "connect", controlled)
    async with factory.begin() as s:
        driver = await driver_ref(s, 3)
        token = access(await s.get(AuthSession, driver.session_id))
    async with listening(factory) as hub, socket(hub, token) as (_, received):
        assert (await received.get())["type"] == "websocket.accept"
        listeners[0].terminate()
        _, withdraw, offer_id = await offer(factory, 1)
        await drain(factory)
        async with factory() as s:
            active = (await driver_state(s, driver)).offer
            assert active.offer_id == offer_id
            assert active.expires_at == MOMENT + timedelta(seconds=15)
        assert received.empty()
        resume.set()
        sync = json.loads((await received.get())["text"])
        assert sync == {"type": "sync_required", "server_time": "2026-01-01T00:00:00Z"}
        async with factory() as s:
            await withdraw(s)
        await drain(factory)
        assert json.loads((await received.get())["text"])["version"] == 3
    assert len(listeners) == 2 and all(conn.is_closed() for conn in listeners)


async def test_two_passengers_end_of_participation_and_duplicates(independent_sessions):
    factory = independent_sessions
    async with factory.begin() as s:
        driver = await driver_ref(s, 3)
    first, current, second, following, _ = await pair(factory, driver)
    decide = await breakdown(factory, driver, first, current, following)
    async with factory() as s:
        await decide(s)
        await decide(s)
    await drain(factory)
    async with factory() as s:
        passengers = {
            oid: (await s.get(Order, oid)).passenger_id for oid in (first, second)
        }
        versions = {oid: (await s.get(Order, oid)).version for oid in (first, second)}
        rows = (await s.scalars(select(OutboxEvent).order_by(OutboxEvent.id))).all()
        delivered = []
        for row in rows:
            own = passengers[row.order_id]
            other = passengers[second if row.order_id == first else first]
            assert await signal_for(s, other, row.id) is None
            expected = row.payload if row.recipient_id == own else None
            assert await signal_for(s, own, row.id) == expected
            if payload := await signal_for(s, driver.user_id, row.id):
                delivered.append((payload["order_id"], payload["version"]))
                assert await signal_for(s, driver.user_id, row.id) == payload
        assert sorted(delivered) == sorted(versions.items())
        assert await s.scalar(select(func.count()).select_from(OrderEvent)) == sum(
            versions.values()
        )
