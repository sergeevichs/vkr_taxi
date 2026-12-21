"""Изменения заказа под блокировками сервиса команды."""

from datetime import datetime

from app.core.errors import ServiceError
from app.orders.models import Assignment, Order
from app.orders.rules import ACTIVE_STATUSES, OrderActor, OrderStatus, can_transition


def transition(
    order: Order,
    target: OrderStatus,
    actor: OrderActor,
    now: datetime,
    *,
    reason: str | None = None,
) -> str:
    previous = order.status
    if not can_transition(previous, target, actor):
        raise ServiceError("transition_forbidden")
    order.status = target
    if target == OrderStatus.IN_TRIP:
        order.trip_started_at = now
    if target not in ACTIVE_STATUSES:
        if not reason:
            raise ValueError("Для завершения нужна причина")
        order.finished_at = now
        order.finish_reason = reason
        order.dispatcher_reason = None
        order.retry_at = None
    return previous


def release(assignment: Assignment, now: datetime, reason: str) -> None:
    if assignment.ended_at is not None:
        raise ServiceError("assignment_inactive")
    assignment.ended_at = now
    assignment.end_reason = reason
