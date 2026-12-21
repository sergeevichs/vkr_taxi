"""Событие, версия заказа и сигналы для конкретных получателей в транзакции команды."""

from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.dispatch.models import DriverOffer
from app.notifications.models import OutboxEvent
from app.orders.models import Assignment, EventType, Order, OrderEvent


async def record_event(
    session: AsyncSession,
    order: Order,
    *,
    event_type: EventType,
    now: datetime,
    actor_id: int | None,
    from_status: str | None,
    recipients: set[int],
    offer: DriverOffer | None = None,
    assignment: Assignment | None = None,
    reason: str | None = None,
    evidence: dict | None = None,
) -> OrderEvent:
    if offer is not None and offer.order_id != order.id:
        raise ValueError("Предложение относится к другому заказу")
    if assignment is not None and (
        assignment.order_id != order.id
        or (offer is not None and assignment.accepted_offer_id != offer.id)
    ):
        raise ValueError("Назначение не соответствует заказу или предложению")
    if event_type != EventType.CREATED:
        order.version += 1
    event = OrderEvent(
        order_id=order.id,
        sequence=order.version,
        event_type=event_type,
        from_status=from_status,
        to_status=order.status,
        reason=reason,
        evidence=evidence,
        actor_id=actor_id,
        occurred_at=now,
        offer_id=offer.id if offer else None,
        assignment_id=assignment.id if assignment else None,
    )
    session.add(event)
    await session.flush()
    payload = {
        "type": "order.changed",
        "event_id": event.id,
        "order_id": order.id,
        "version": event.sequence,
        "occurred_at": now.isoformat().replace("+00:00", "Z"),
    }
    offer_event = event_type in (
        EventType.OFFER_SENT,
        EventType.OFFER_REVOKED,
        EventType.OFFER_EXPIRED,
        EventType.OFFER_DECLINED,
    )
    if offer_event and offer is None:
        raise ValueError("Не задано предложение")
    for user_id in sorted(recipients):
        # При отмене с отзывом у заказа одна версия. ID предложения нужен только адресату.
        signal = payload
        if offer_event or (
            event_type == EventType.CANCELLED
            and offer
            and user_id != order.passenger_id
        ):
            signal = {**payload, "type": "offer.changed", "offer_id": offer.id}
        session.add(
            OutboxEvent(
                order_id=order.id,
                sequence=event.sequence,
                recipient_id=user_id,
                payload=signal,
            )
        )
    return event
