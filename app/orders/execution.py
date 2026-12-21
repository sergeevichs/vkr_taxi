"""М28–М32. Выполнение текущей поездки. Диспетчер использует те же исходы."""

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BeforeValidator, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.common import CommandInput
from app.auth.tokens import SessionRef
from app.core.errors import ServiceError
from app.db.commands import Command
from app.drivers.models import DriverPosition, DriverProfile
from app.drivers.profiles import set_serviceability
from app.drivers.rules import PositionStatus, position_status
from app.drivers.shifts import finish_closing
from app.geo.distance import distance_m
from app.orders.changes import release, transition
from app.orders.events import record_event
from app.orders.models import Assignment, EventType, Order
from app.orders.rules import (
    AssignmentKind,
    DispatcherReason,
    OrderActor,
    OrderStatus,
    arrival_verified,
    driver_actions,
    no_show_available_at,
)
from app.orders.schemas import Receipt, receipt
from app.orders.work import Work, lock_work


class Action(StrEnum):
    ARRIVE = "arrive"
    START = "start"
    COMPLETE = "complete"
    NO_SHOW = "no_show"
    BREAKDOWN = "breakdown"


_QUESTIONS = {
    Action.ARRIVE: DispatcherReason.ARRIVAL_CHECK,
    Action.NO_SHOW: DispatcherReason.NO_SHOW_CHECK,
    Action.BREAKDOWN: DispatcherReason.BREAKDOWN,
}


def _confirmed(value: object) -> bool:
    if value is not True:
        raise ValueError("Нужно явное подтверждение")
    return True


type Confirmed = Annotated[Literal[True], BeforeValidator(_confirmed)]


class StartTrip(CommandInput):
    destination_confirmed: Confirmed


class CompleteTrip(CommandInput):
    cash_received: Confirmed


class Breakdown(CommandInput):
    comment: str | None = None

    @field_validator("comment")
    @classmethod
    def validate_comment(cls, value: str | None) -> str | None:
        if value and "\0" in value:
            raise ValueError("Недопустимый символ")
        return (value or "").strip() or None


class Report(Receipt):
    result: Literal["arrived", "no_show", "review_requested"]


def _stamp(value: datetime | None) -> str | None:
    return value.isoformat().replace("+00:00", "Z") if value is not None else None


def arrival_evidence(
    driver: DriverProfile, point: DriverPosition | None, order: Order, now: datetime
) -> dict:
    meters = (
        distance_m(point.latitude, point.longitude, order.pickup_lat, order.pickup_lon)
        if point
        else None
    )
    return {
        "measured_at": _stamp(point.measured_at) if point else None,
        "received_at": _stamp(point.received_at) if point else None,
        "accuracy_m": float(point.accuracy_m) if point else None,
        "distance_to_pickup_m": meters,
        "usable": point is not None
        and position_status(now, point.measured_at, point.accuracy_m)
        == PositionStatus.USABLE,
        "last_seen_at": _stamp(driver.last_seen_at),
    }


def require_wait(job: Assignment, now: datetime) -> None:
    eligible_at = no_show_available_at(job.arrived_at)
    if eligible_at is None:
        raise ServiceError("transition_forbidden")
    if now < eligible_at:
        raise ServiceError("too_early", details={"eligible_at": _stamp(eligible_at)})


async def job_event(
    session: AsyncSession,
    work: Work,
    job: Assignment,
    now: datetime,
    actor_id: int,
    event: EventType,
    previous: str,
    *,
    reason: str | None = None,
    evidence: dict | None = None,
) -> None:
    order = work.orders[job.order_id]
    await record_event(
        session,
        order,
        event_type=event,
        now=now,
        actor_id=actor_id,
        from_status=previous,
        recipients={order.passenger_id, work.driver.user_id},
        assignment=job,
        reason=reason,
        evidence=evidence,
    )


async def confirm_report(
    session: AsyncSession,
    work: Work,
    now: datetime,
    actor_id: int,
    action: Action,
    *,
    reason: str | None = None,
) -> None:
    job = work.current
    order = work.orders[job.order_id]
    actor = (
        OrderActor.DRIVER if actor_id == work.driver.user_id else OrderActor.DISPATCHER
    )
    order.dispatcher_reason = None
    if action == Action.ARRIVE:
        previous = transition(order, OrderStatus.ARRIVED, actor, now)
        job.arrived_at = now
        event = EventType.ARRIVED
    else:
        require_wait(job, now)
        previous = transition(
            order, OrderStatus.CANCELLED, actor, now, reason="no_show"
        )
        release(job, now, "no_show")
        event = EventType.CANCELLED
        await finish_closing(session, work.driver)
    await job_event(
        session,
        work,
        job,
        now,
        actor_id,
        event,
        previous,
        reason=reason or order.finish_reason,
    )


async def _report(
    session: AsyncSession,
    work: Work,
    now: datetime,
    action: Action,
    comment: str | None,
) -> Report:
    job = work.current
    order = work.orders[job.order_id]
    actor_id = work.driver.user_id
    question = _QUESTIONS[action]
    result = "review_requested"
    if action == Action.BREAKDOWN:
        work.driver.accepts_offers = False
        set_serviceability(work.vehicle, False)
        await work.revoke(session, now, actor_id)
        for affected in (job, work.following):
            if affected is not None:
                linked = work.orders[affected.order_id]
                linked.dispatcher_reason = question
                await job_event(
                    session,
                    work,
                    affected,
                    now,
                    actor_id,
                    EventType.REVIEW_REQUESTED,
                    linked.status,
                    reason=comment if affected == job else question,
                )
    else:
        evidence = arrival_evidence(work.driver, work.position, order, now)
        if arrival_verified(
            evidence["distance_to_pickup_m"], usable=evidence["usable"]
        ):
            await confirm_report(session, work, now, actor_id, action)
            result = "arrived" if action == Action.ARRIVE else "no_show"
        else:
            order.dispatcher_reason = question
            await job_event(
                session,
                work,
                job,
                now,
                actor_id,
                EventType.REVIEW_REQUESTED,
                order.status,
                reason=question,
                evidence=evidence,
            )
    return Report(**receipt(order).model_dump(), result=result)


async def _complete(session: AsyncSession, work: Work, now: datetime) -> None:
    job = work.current
    driver = work.driver
    order = work.orders[job.order_id]
    previous = transition(
        order, OrderStatus.COMPLETED, OrderActor.DRIVER, now, reason="completed"
    )
    release(job, now, "completed")
    # flush внутри job_event освобождает U5–U6 до изменения вида следующего назначения.
    await job_event(
        session,
        work,
        job,
        now,
        driver.user_id,
        EventType.COMPLETED,
        previous,
        reason="completed",
    )
    if following := work.following:
        next_order = work.orders[following.order_id]
        previous = transition(next_order, OrderStatus.EN_ROUTE, OrderActor.DRIVER, now)
        following.kind = AssignmentKind.CURRENT
        following.current_since = now
        following.latest_eta_s = following.eta_updated_at = None
        await job_event(
            session,
            work,
            following,
            now,
            driver.user_id,
            EventType.PICKUP_STARTED,
            previous,
        )
    await finish_closing(session, driver)


async def _execute(
    session: AsyncSession,
    work: Work,
    action: Action,
    now: datetime,
    comment: str | None,
) -> Receipt | Report:
    job = work.current
    order = work.orders[job.order_id]
    question = order.dispatcher_reason
    if question is not None and question == _QUESTIONS.get(action):
        return Report(**receipt(order).model_dump(), result="review_requested")
    if (
        action == Action.NO_SHOW
        and order.status == OrderStatus.ARRIVED
        and question is None
    ):
        require_wait(job, now)
    if action not in driver_actions(
        order.status,
        kind=job.kind,
        now=now,
        arrived_at=job.arrived_at,
        question=question,
    ):
        raise ServiceError("transition_forbidden")
    if action == Action.START:
        previous = transition(order, OrderStatus.IN_TRIP, OrderActor.DRIVER, now)
        await job_event(
            session,
            work,
            job,
            now,
            work.driver.user_id,
            EventType.TRIP_STARTED,
            previous,
        )
    elif action == Action.COMPLETE:
        await _complete(session, work, now)
    else:
        return await _report(session, work, now, action, comment)
    return receipt(order)


async def execute(
    session: AsyncSession,
    ref: SessionRef,
    key: UUID,
    assignment_id: int,
    action: Action,
    data: StartTrip | CompleteTrip | Breakdown | None = None,
) -> Receipt | Report:
    if action == Action.BREAKDOWN and data is None:
        data = Breakdown()
    required = {
        Action.START: StartTrip,
        Action.COMPLETE: CompleteTrip,
        Action.BREAKDOWN: Breakdown,
    }
    if not isinstance(data, required.get(action, type(None))):
        raise ServiceError("invalid_input")
    params = {"assignment_id": assignment_id, **(data.model_dump() if data else {})}
    command = Command(ref.user_id, "assignment." + action.value, key, params)
    for _ in range(2):
        async with session.begin():
            locked = await lock_work(session, ref, ref.user_id)
            if locked is None:
                continue
            actor, work = locked
            now = await actor.checked_time(session)
            if saved := await command.replay(session):
                model = Report if "result" in saved.response_body else Receipt
                return model.model_validate(saved.response_body)
            if work.current is None or work.current.id != assignment_id:
                if work.following and work.following.id == assignment_id:
                    raise ServiceError("transition_forbidden")
                old = await session.scalar(
                    select(Assignment.id).where(
                        Assignment.id == assignment_id,
                        Assignment.driver_id == work.driver.id,
                    )
                )
                raise ServiceError("assignment_inactive" if old else "not_found")
            if work.vehicle is None or work.current.vehicle_id != work.vehicle.id:
                raise ServiceError("vehicle_unavailable")
            result = await _execute(
                session,
                work,
                action,
                now,
                data.comment if isinstance(data, Breakdown) else None,
            )
            command.save(session, now, 200, result.model_dump(mode="json"))
            return result
    raise ServiceError("temporarily_unavailable")
