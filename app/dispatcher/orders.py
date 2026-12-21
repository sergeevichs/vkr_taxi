"""Д09–Д10. Признак потери связи вычисляется на момент чтения, история не меняется."""

from urllib.parse import urlencode

from pydantic import Field
from sqlalchemy import and_, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.api.common import MAX_ID, CommandInput
from app.core.errors import ServiceError
from app.dispatch.models import DriverOffer
from app.dispatcher.resolution import allowed_decisions, removal_target
from app.dispatcher.reviews import PAGE_SIZE, check_dispatcher
from app.drivers.access import current_position
from app.drivers.models import DriverPosition, DriverProfile
from app.drivers.rules import contact_window, has_contact
from app.orders.execution import arrival_evidence
from app.orders.models import Assignment, Order, OrderEvent
from app.orders.pagination import decode_cursor, order_cursor
from app.orders.rules import AssignmentKind, OrderStatus
from app.users.models import User


class OrderQuery(CommandInput):
    order_id: int | None = Field(default=None, gt=0, le=MAX_ID)
    status: OrderStatus | None = None
    needs_review: bool | None = None
    cursor: str | None = None

    def location(self, order_id: int | None = None) -> str:
        path = "/dispatcher/orders"
        if order_id is not None:
            path += f"/{order_id}"
        params = self.model_dump(exclude_none=True)
        if self.needs_review is not None:
            params["needs_review"] = str(self.needs_review).lower()
        return path + ("?" + urlencode(params) if params else "")


async def list_orders(session: AsyncSession, token: str, query: OrderQuery) -> dict:
    async with session.begin():
        now = await check_dispatcher(session, token)
        lost = and_(
            Assignment.kind == AssignmentKind.CURRENT,
            or_(
                DriverProfile.last_seen_at.is_(None),
                ~DriverProfile.last_seen_at.between(*contact_window(now)),
            ),
        ).is_(True)
        needs_review = or_(Order.dispatcher_reason.is_not(None), lost)
        stmt = (
            select(
                Order, Assignment.plate, lost.label("lost"), DriverProfile.last_seen_at
            )
            .outerjoin(
                Assignment,
                and_(Assignment.order_id == Order.id, Assignment.ended_at.is_(None)),
            )
            .outerjoin(DriverProfile, DriverProfile.id == Assignment.driver_id)
        )
        if query.order_id:
            stmt = stmt.where(Order.id == query.order_id)
        if query.status:
            stmt = stmt.where(Order.status == query.status)
        if query.needs_review is not None:
            stmt = stmt.where(needs_review if query.needs_review else ~needs_review)
        if query.cursor:
            stmt = stmt.where(
                tuple_(Order.created_at, Order.id)
                < tuple_(*decode_cursor(query.cursor))
            )
        rows = (
            await session.execute(
                stmt.order_by(Order.created_at.desc(), Order.id.desc()).limit(
                    PAGE_SIZE + 1
                )
            )
        ).all()
        following = None
        if len(rows) > PAGE_SIZE:
            last = rows[PAGE_SIZE - 1].Order
            following = query.model_copy(
                update={"cursor": order_cursor(last.created_at, last.id)}
            ).location()
        return {"rows": rows[:PAGE_SIZE], "following": following, "now": now}


async def order_details(session: AsyncSession, token: str, order_id: int) -> dict:
    async with session.begin():
        # Фиксируем версию на время короткого чтения предложений и истории.
        await check_dispatcher(session, token)
        order = await session.get(
            Order, order_id, with_for_update={"read": True}, populate_existing=True
        )
        if not order:
            raise ServiceError("not_found")
        other = aliased(Assignment)
        linked = aliased(Order)
        row = (
            await session.execute(
                select(Assignment, DriverProfile, DriverPosition, other, linked)
                .join(DriverProfile, DriverProfile.id == Assignment.driver_id)
                .outerjoin(DriverPosition, DriverPosition.driver_id == DriverProfile.id)
                .outerjoin(
                    other,
                    and_(
                        other.driver_id == Assignment.driver_id,
                        other.ended_at.is_(None),
                        other.id != Assignment.id,
                    ),
                )
                .outerjoin(linked, linked.id == other.order_id)
                .where(Assignment.order_id == order.id, Assignment.ended_at.is_(None))
                .execution_options(populate_existing=True)
            )
        ).one_or_none()
        job, driver, point, related, other_order = row or (None,) * 5
        now = await check_dispatcher(session, token)
        current = job is not None and job.kind == AssignmentKind.CURRENT
        contact = driver is not None and has_contact(now, driver.last_seen_at)
        decisions = allowed_decisions(order, has_current=current, contact=contact)
        evidence = None
        if driver:
            evidence = arrival_evidence(
                driver, current_position(driver, point), order, now
            )
        offers = (
            await session.scalars(
                select(DriverOffer)
                .where(DriverOffer.order_id == order_id)
                .order_by(DriverOffer.id)
            )
        ).all()
        jobs = (
            await session.scalars(
                select(Assignment)
                .where(Assignment.order_id == order_id)
                .order_by(Assignment.id)
            )
        ).all()
        history = (
            await session.execute(
                select(OrderEvent, User.name, User.account_type)
                .outerjoin(User, User.id == OrderEvent.actor_id)
                .where(OrderEvent.order_id == order_id)
                .order_by(OrderEvent.sequence)
            )
        ).all()
        return dict(
            now=now,
            order=order,
            job=job,
            related=related,
            linked=other_order,
            lost=current and not contact,
            decisions=decisions,
            evidence=evidence,
            offers=offers,
            jobs=jobs,
            history=history,
            target=removal_target(order) if current else None,
            linked_target=removal_target(other_order) if current and related else None,
        )
