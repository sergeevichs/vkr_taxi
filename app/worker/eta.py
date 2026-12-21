"""Обновление времени подачи по действующему назначению, без условий новой выдачи."""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import clock
from app.dispatch.fleet import load_fleet
from app.dispatch.matching import estimate_path
from app.drivers.rules import PositionStatus, position_status
from app.geo.osrm import Osrm, RoutingError
from app.geo.schemas import Coordinates
from app.orders.locks import lock_car_and_position, lock_orders, lock_profiles
from app.orders.models import Assignment, Order
from app.orders.rules import AssignmentKind, DispatcherReason, OrderStatus


@dataclass(frozen=True)
class Path:
    version: int
    assignment_id: int
    current_id: int
    driver_user_id: int
    shift_no: int
    vehicle_id: int
    origin: Coordinates
    pickup: Coordinates
    dropoff: Coordinates | None
    previous_update: datetime | None


async def _snapshot(
    session: AsyncSession, order_id: int, *, lock: bool = False
) -> tuple[Path, Assignment, datetime] | None:
    query = (
        select(Order, Assignment)
        .join(Assignment, Assignment.order_id == Order.id)
        .where(Order.id == order_id, Assignment.ended_at.is_(None))
        .execution_options(populate_existing=True)
    )
    if lock:
        query = query.with_for_update(of=Assignment, key_share=True)
    row = (await session.execute(query)).one_or_none()
    if not row:
        return None
    order, job = row
    if order.dispatcher_reason == DispatcherReason.BREAKDOWN:
        return None
    fleet = await load_fleet(session, driver_id=job.driver_id)
    if not fleet:
        return None
    driver = fleet[0]
    current = driver.current
    now = await clock.database_time(session)
    if (
        not current
        or driver.vehicle_id != job.vehicle_id
        or current.vehicle_id != job.vehicle_id
        or position_status(now, driver.measured_at, driver.accuracy_m)
        != PositionStatus.USABLE
    ):
        return None
    following = job.kind == AssignmentKind.NEXT
    if following:
        if (
            order.status != OrderStatus.WAITING
            or current.status != OrderStatus.IN_TRIP
            or current.under_review
        ):
            return None
    elif order.status != OrderStatus.EN_ROUTE or current.assignment_id != job.id:
        return None
    path = Path(
        order.version,
        job.id,
        current.assignment_id,
        driver.user_id,
        driver.shift_no,
        job.vehicle_id,
        driver.origin,
        (order.pickup_lon, order.pickup_lat),
        current.dropoff if following else None,
        job.eta_updated_at,
    )
    return path, job, now


async def refresh_eta(session: AsyncSession, order_id: int, roads: Osrm) -> bool:
    async with session.begin():
        snapshot = await _snapshot(session, order_id)
        if not snapshot:
            return False
        path, _, measured = snapshot
    try:
        eta = await estimate_path(
            roads.duration, path.origin, path.pickup, dropoff=path.dropoff
        )
    except RoutingError:
        # Временный сбой сохраняет прежнюю пару, отсутствие пути очищает её.
        return False

    async with session.begin():
        driver = (await lock_profiles(session, {path.driver_user_id})).get(
            path.driver_user_id
        )
        if not driver:
            return False
        await lock_car_and_position(session, driver)
        await lock_orders(session, {order_id})
        fresh = await _snapshot(session, order_id, lock=True)
        if (
            not fresh
            or fresh[0] != path
            or (path.previous_update and path.previous_update > measured)
        ):
            return False
        job = fresh[1]
        job.latest_eta_s = eta
        job.eta_updated_at = measured if eta is not None else None
        return True
