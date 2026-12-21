"""Д11. Диспетчер принимает решение по свежей карточке текущего назначения."""

from datetime import datetime
from enum import StrEnum
from typing import Self
from uuid import UUID

from pydantic import AwareDatetime, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.common import MAX_ID, CommandInput, PositiveID
from app.auth.identity import load_actor, session_by_token
from app.auth.models import OtpPurpose
from app.core.errors import ServiceError
from app.db.commands import Command
from app.dispatch.rules import MAX_SEARCH_ROUNDS
from app.dispatch.search import clear_retry
from app.dispatcher.reviews import DecisionResult
from app.drivers.models import DriverProfile
from app.drivers.profiles import set_serviceability
from app.drivers.rules import ShiftState, has_contact
from app.drivers.shifts import finish_closing
from app.orders.changes import release, transition
from app.orders.events import record_event
from app.orders.execution import Action, confirm_report, job_event
from app.orders.locks import lock_orders
from app.orders.models import Assignment, EventType, Order
from app.orders.rules import DispatcherReason, OrderActor, OrderStatus
from app.orders.work import Work, lock_work
from app.users.models import AccountType


class Decision(StrEnum):
    ARRIVAL = "confirm_arrival"
    NO_SHOW = "confirm_no_show"
    BREAKDOWN = "confirm_breakdown"
    UNAVAILABLE = "confirm_unavailable"
    REJECT = "reject_report"
    RESUME = "resume_search"


class Resolution(CommandInput):
    expected_version: PositiveID
    assignment_id: PositiveID | None = None
    expected_next_assignment_id: PositiveID | None = None
    expected_last_seen_at: AwareDatetime | None = None
    decision: Decision
    reason: str

    @model_validator(mode="after")
    def check_fields(self) -> Self:
        self.reason = self.reason.strip()
        if not self.reason or "\0" in self.reason:
            raise ValueError("Укажите обоснование")
        if (self.decision == Decision.RESUME) != (self.assignment_id is None):
            raise ValueError("Проверьте назначение")
        if (
            self.decision in (Decision.BREAKDOWN, Decision.UNAVAILABLE)
            and "expected_next_assignment_id" not in self.model_fields_set
        ):
            raise ValueError("Нужно явно указать, есть ли следующее назначение")
        if (
            self.decision == Decision.UNAVAILABLE
            and "expected_last_seen_at" not in self.model_fields_set
        ):
            raise ValueError("Нужно явно указать последнее время связи")
        return self


def allowed_decisions(
    order: Order, *, has_current: bool, contact: bool
) -> tuple[Decision, ...]:
    """Общая проверка для карточки Д10 и исполнения Д11."""
    reason = order.dispatcher_reason
    if (
        order.status == OrderStatus.SEARCHING
        and reason == DispatcherReason.ROUTING_ERROR
    ):
        return (Decision.RESUME,)
    if not has_current:
        return ()
    if reason == DispatcherReason.BREAKDOWN:
        return (Decision.BREAKDOWN, Decision.REJECT)
    choices = ()
    if (
        reason == DispatcherReason.ARRIVAL_CHECK
        and order.status == OrderStatus.EN_ROUTE
    ):
        choices = (Decision.ARRIVAL, Decision.REJECT)
    if reason == DispatcherReason.NO_SHOW_CHECK and order.status == OrderStatus.ARRIVED:
        choices = (Decision.NO_SHOW, Decision.REJECT)
    if not contact:
        choices += (Decision.UNAVAILABLE,)
    return choices


def removal_target(order: Order) -> OrderStatus:
    """Общий прогноз Д10 и переход Д11 при подтверждённом выбытии."""
    if order.status == OrderStatus.IN_TRIP:
        return OrderStatus.INTERRUPTED
    if order.round_no < MAX_SEARCH_ROUNDS:
        return OrderStatus.SEARCHING
    return OrderStatus.UNFULFILLED


async def _remove(
    session: AsyncSession, work: Work, now: datetime, actor_id: int, data: Resolution
) -> None:
    reason = "breakdown" if data.decision == Decision.BREAKDOWN else "unavailable"
    work.driver.accepts_offers = False
    await work.revoke(session, now, actor_id)
    for job in (work.current, work.following):
        if job is None:
            continue
        order = work.orders[job.order_id]
        release(job, now, reason)
        order.dispatcher_reason = None
        target = removal_target(order)
        if target == OrderStatus.INTERRUPTED:
            event = EventType.INTERRUPTED
        elif target == OrderStatus.SEARCHING:
            event = EventType.SEARCH_RESTARTED
            order.round_no += 1
            order.candidate_queue = None
            order.last_position = 0
            clear_retry(order)
        else:
            event = EventType.UNFULFILLED
        previous = transition(order, target, OrderActor.DISPATCHER, now, reason=reason)
        await job_event(
            session,
            work,
            job,
            now,
            actor_id,
            event,
            previous,
            reason=data.reason,
            evidence={"round_no": order.round_no}
            if event == EventType.SEARCH_RESTARTED
            else None,
        )
    work.driver.shift_state = ShiftState.CLOSING
    await finish_closing(session, work.driver)


async def _reject(
    session: AsyncSession, work: Work, now: datetime, actor_id: int, reason: str
) -> None:
    jobs = [work.current]
    if (
        work.orders[work.current.order_id].dispatcher_reason
        == DispatcherReason.BREAKDOWN
    ):
        # Д08 не меняет исправность используемой на смене машины.
        set_serviceability(work.vehicle, True)
        if work.following:
            jobs.append(work.following)
    for job in jobs:
        order = work.orders[job.order_id]
        order.dispatcher_reason = None
        await job_event(
            session,
            work,
            job,
            now,
            actor_id,
            EventType.REPORT_REJECTED,
            order.status,
            reason=reason,
        )


async def _decide(
    session: AsyncSession,
    order: Order,
    work: Work | None,
    data: Resolution,
    now: datetime,
    actor_id: int,
) -> None:
    if data.expected_version != order.version:
        raise ServiceError("stale_decision")
    current = work.current if work else None
    if data.assignment_id is not None and (
        current is None
        or current.id != data.assignment_id
        or current.order_id != order.id
    ):
        raise ServiceError("stale_decision")
    last_seen = work.driver.last_seen_at if work else None
    if data.decision not in allowed_decisions(
        order, has_current=current is not None, contact=has_contact(now, last_seen)
    ):
        raise ServiceError("stale_decision")
    if data.decision == Decision.RESUME:
        order.dispatcher_reason = None
        clear_retry(order)
        await record_event(
            session,
            order,
            now=now,
            actor_id=actor_id,
            event_type=EventType.SEARCH_RESUMED,
            from_status=order.status,
            reason=data.reason,
            recipients={order.passenger_id},
        )
        return
    if (
        order.dispatcher_reason == DispatcherReason.BREAKDOWN
        or data.decision == Decision.UNAVAILABLE
    ):
        if "expected_next_assignment_id" not in data.model_fields_set:
            raise ServiceError("invalid_input")
        following = work.following.id if work.following else None
        if following != data.expected_next_assignment_id:
            raise ServiceError("stale_decision")
    if (
        data.decision == Decision.UNAVAILABLE
        and data.expected_last_seen_at != last_seen
    ):
        raise ServiceError("stale_decision")
    if data.decision == Decision.REJECT:
        await _reject(session, work, now, actor_id, data.reason)
    elif data.decision in (Decision.BREAKDOWN, Decision.UNAVAILABLE):
        await _remove(session, work, now, actor_id, data)
    else:
        action = Action.ARRIVE if data.decision == Decision.ARRIVAL else Action.NO_SHOW
        await confirm_report(session, work, now, actor_id, action, reason=data.reason)


async def resolve_order(
    session: AsyncSession, token: str, key: UUID, order_id: int, data: Resolution
) -> DecisionResult:
    if isinstance(order_id, bool) or not 0 < order_id <= MAX_ID:
        raise ServiceError("invalid_input")
    for _ in range(2):
        async with session.begin():
            ref = await session_by_token(session, token, OtpPurpose.DISPATCHER)
            command = Command(
                ref.user_id,
                "order.resolve",
                key,
                {
                    "order_id": order_id,
                    **data.model_dump(mode="json", exclude_unset=True),
                },
            )
            owner = None
            if data.assignment_id is not None:
                owner = await session.scalar(
                    select(DriverProfile.user_id)
                    .join(Assignment, Assignment.driver_id == DriverProfile.id)
                    .where(
                        Assignment.id == data.assignment_id,
                        Assignment.order_id == order_id,
                    )
                )
            if owner is None:
                actor = await load_actor(
                    session, ref, account_type=AccountType.DISPATCHER
                )
                work = None
                order = (await lock_orders(session, {order_id})).get(order_id)
            else:
                locked = await lock_work(
                    session, ref, owner, role=AccountType.DISPATCHER
                )
                if locked is None:
                    continue
                actor, work = locked
                order = work.orders.get(order_id)
            now = await actor.checked_time(session)
            if saved := await command.replay(session):
                return DecisionResult.model_validate(saved.response_body)
            if order is None:
                raise ServiceError("stale_decision" if owner else "not_found")
            await _decide(session, order, work, data, now, ref.user_id)
            result = DecisionResult(
                outcome=data.decision, location=f"/dispatcher/orders/{order_id}"
            )
            command.save(session, now, 303, result.model_dump(mode="json"))
            return result
    raise ServiceError("temporarily_unavailable")
