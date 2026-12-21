"""Снимок фактов S07 одним запросом PostgreSQL, без внешнего ввода-вывода."""

from sqlalchemy import and_, exists, literal, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.dispatch.matching import ActiveTrip, DriverFacts
from app.dispatch.models import DriverOffer
from app.dispatch.rules import OfferOutcome
from app.drivers.access import current_position
from app.drivers.models import DriverPosition, DriverProfile, Vehicle
from app.orders.models import Assignment, Order
from app.orders.rules import AssignmentKind
from app.users.models import AccountType, User


async def load_fleet(
    session: AsyncSession, *, order_id: int | None = None, driver_id: int | None = None
) -> list[DriverFacts]:
    """Для повторной проверки читать одного водителя под уже взятыми блокировками."""
    active_job = and_(
        Assignment.driver_id == DriverProfile.id, Assignment.ended_at.is_(None)
    )
    next_job = (
        exists()
        .where(active_job, Assignment.kind == AssignmentKind.NEXT)
        .correlate(DriverProfile)
    )
    declined = (
        exists()
        .where(
            DriverOffer.driver_id == DriverProfile.id,
            DriverOffer.order_id == order_id,
            DriverOffer.outcome == OfferOutcome.DECLINED,
        )
        .correlate(DriverProfile)
        if order_id is not None
        else literal(False)
    )
    query = (
        select(
            DriverProfile,
            Vehicle,
            DriverPosition,
            User.is_active,
            Assignment,
            Order,
            next_job,
            DriverOffer.id,
            DriverOffer.expires_at,
            declined,
        )
        .select_from(DriverProfile)
        .join(User, User.id == DriverProfile.user_id)
        .join(Vehicle, Vehicle.id == DriverProfile.selected_vehicle_id)
        .join(DriverPosition, DriverPosition.driver_id == DriverProfile.id)
        .outerjoin(
            Assignment, and_(active_job, Assignment.kind == AssignmentKind.CURRENT)
        )
        .outerjoin(Order, Order.id == Assignment.order_id)
        .outerjoin(
            DriverOffer,
            and_(
                DriverOffer.driver_id == DriverProfile.id,
                DriverOffer.outcome == OfferOutcome.PENDING,
            ),
        )
        .where(User.account_type == AccountType.PERSONAL)
        .execution_options(populate_existing=True)
    )
    if driver_id is not None:
        query = query.where(DriverProfile.id == driver_id)
    fleet = []
    for (
        driver,
        vehicle,
        point,
        active,
        job,
        order,
        has_next,
        offer_id,
        expires_at,
        refused,
    ) in await session.execute(query):
        if current_position(driver, point) is None:
            continue
        trip = None
        if job is not None:
            trip = ActiveTrip(
                assignment_id=job.id,
                vehicle_id=job.vehicle_id,
                status=order.status,
                dropoff=(order.dropoff_lon, order.dropoff_lat),
                under_review=order.dispatcher_reason is not None,
            )
        fleet.append(
            DriverFacts(
                driver_id=driver.id,
                user_id=driver.user_id,
                vehicle_id=vehicle.id,
                shift_no=driver.shift_no,
                origin=(point.longitude, point.latitude),
                active=active,
                driver_status=driver.review_status,
                vehicle_status=vehicle.review_status,
                serviceable=vehicle.is_serviceable,
                shift_state=driver.shift_state,
                accepts_offers=driver.accepts_offers,
                last_seen_at=driver.last_seen_at,
                measured_at=point.measured_at,
                accuracy_m=float(point.accuracy_m),
                current=trip,
                has_next=has_next,
                pending=(offer_id, expires_at) if offer_id is not None else None,
                declined=refused,
            )
        )
    return fleet
