"""WS01 передаёт подсказки для чтения М11 и М25. Команд и выбора номера здесь нет."""

import asyncio

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import socket_access
from app.auth.identity import load_actor
from app.auth.tokens import SessionRef
from app.core.errors import ServiceError
from app.core.policy import WORKER_INTERVAL_S
from app.dispatch.models import DriverOffer
from app.dispatch.rules import OfferOutcome
from app.drivers.models import DriverProfile
from app.notifications.listener import Hub, Inbox
from app.notifications.models import OutboxEvent
from app.orders.models import Assignment, EventType, Order, OrderEvent

router = APIRouter()


async def signal_for(session: AsyncSession, user_id: int, row_id: int) -> dict | None:
    result = await session.execute(
        select(OutboxEvent, OrderEvent, Order.passenger_id, Assignment, DriverOffer)
        .join(Order, Order.id == OutboxEvent.order_id)
        .join(
            OrderEvent,
            (OrderEvent.order_id == Order.id)
            & (OrderEvent.sequence == OutboxEvent.sequence),
        )
        .outerjoin(Assignment, Assignment.id == OrderEvent.assignment_id)
        .outerjoin(DriverOffer, DriverOffer.id == OrderEvent.offer_id)
        .where(
            OutboxEvent.id == row_id,
            OutboxEvent.recipient_id == user_id,
            OutboxEvent.published_at.is_not(None),
        )
    )
    row = result.one_or_none()
    if row is None:
        return None
    item, event, passenger_id, job, offer = row
    if passenger_id == user_id:
        return item.payload if item.payload["type"] == "order.changed" else None
    driver_id = await session.scalar(
        select(DriverProfile.id).where(DriverProfile.user_id == user_id)
    )
    if job and job.driver_id == driver_id:
        if job.ended_at is None or (
            job.ended_at == event.occurred_at
            and event.event_type
            in (
                EventType.COMPLETED,
                EventType.CANCELLED,
                EventType.INTERRUPTED,
                EventType.SEARCH_RESTARTED,
                EventType.UNFULFILLED,
            )
        ):
            return item.payload
    elif offer and offer.driver_id == driver_id:
        if (
            event.event_type != EventType.OFFER_SENT
            or offer.outcome == OfferOutcome.PENDING
        ):
            return item.payload
    return None


async def _send(websocket: WebSocket, hub: Hub, ref: SessionRef, inbox: Inbox) -> None:
    while True:
        try:
            row_id = await asyncio.wait_for(inbox.get(), timeout=WORKER_INTERVAL_S)
        except TimeoutError:
            row_id = 0  # Только проверка сессии, в том числе при отсутствии событий.
        async with hub.factory() as session:
            actor = await load_actor(session, ref, lock=False)
            now = await actor.checked_time(session)
            if row_id == 0:
                continue
            if row_id is None:
                payload = {
                    "type": "sync_required",
                    "server_time": now.isoformat().replace("+00:00", "Z"),
                }
            else:
                payload = await signal_for(session, ref.user_id, row_id)
        if payload is not None:
            await websocket.send_json(payload)


@router.websocket("/ws")
async def events(websocket: WebSocket) -> None:
    hub: Hub = websocket.app.state.hub
    try:
        if websocket.query_params:
            raise ServiceError("invalid_input")
        ref = await socket_access(websocket)
        async with hub.factory() as session:
            actor = await load_actor(session, ref, lock=False)
            await actor.checked_time(session)
        with hub.subscribe(ref.user_id) as inbox:
            await websocket.accept()
            sender = asyncio.create_task(_send(websocket, hub, ref, inbox))
            receiver = asyncio.create_task(websocket.receive())
            try:
                done, _ = await asyncio.wait(
                    (sender, receiver), return_when=asyncio.FIRST_COMPLETED
                )
                if sender in done:
                    sender.result()
                if (
                    receiver in done
                    and receiver.result()["type"] == "websocket.receive"
                ):
                    await websocket.close(code=1008)
            finally:
                sender.cancel()
                receiver.cancel()
                await asyncio.gather(sender, receiver, return_exceptions=True)
    except ServiceError:
        await websocket.close(code=1008)
    except WebSocketDisconnect:
        pass
