from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.tokens import SessionRef
from app.core.config import settings
from app.core.errors import ServiceError
from app.db.commands import Command
from app.dispatch.offers import finish_offer, lock_pending_offer
from app.dispatch.rules import OfferOutcome
from app.drivers.access import (
    load_driver,
    owned_vehicle,
    require_approved,
    require_available,
    require_closed,
)
from app.drivers.models import DriverProfile
from app.drivers.rules import PositionSource, ShiftState
from app.drivers.schemas import (
    Availability,
    OpenedShift,
    OpenShift,
    ShiftNumber,
    ShiftResult,
)
from app.orders.obligations import active_order_id, has_assignment, pending_offer


def require_shift(driver: DriverProfile, shift_no: int) -> None:
    if driver.shift_state == ShiftState.CLOSED or driver.shift_no != shift_no:
        raise ServiceError("shift_conflict")


async def finish_closing(session: AsyncSession, driver: DriverProfile) -> None:
    """Вызывать под блокировкой профиля после освобождения обязательств."""
    if driver.shift_state != ShiftState.CLOSING or await has_assignment(
        session, driver.id
    ):
        return
    driver.shift_state = ShiftState.CLOSED
    driver.shift_opened_at = None
    driver.position_source = None
    driver.position_session_id = None
    driver.last_seen_at = None


async def open_shift(
    session: AsyncSession,
    ref: SessionRef,
    key: UUID,
    data: OpenShift,
) -> OpenedShift:
    async with session.begin():
        actor, driver = await load_driver(session, ref)
        vehicle = await owned_vehicle(session, driver.id, data.expected_vehicle_id)
        now = await actor.checked_time(session)
        command = Command(
            actor.user.id, "shift.open", key, data.model_dump(mode="json")
        )
        if saved := await command.replay(session):
            return OpenedShift.model_validate(saved.response_body)
        require_closed(driver)
        if (
            driver.shift_no != data.expected_shift_no
            or driver.selected_vehicle_id != data.expected_vehicle_id
        ):
            raise ServiceError("shift_conflict")
        require_approved(driver)
        require_available(vehicle)
        if (
            data.position_source == PositionSource.SIMULATOR
            and not settings.demo_simulator
        ):
            raise ServiceError("role_forbidden")
        if await active_order_id(session, actor.user.id) is not None:
            raise ServiceError("active_order_exists")
        if await has_assignment(session, driver.id) or await pending_offer(
            session, driver.id
        ):
            raise ServiceError("shift_conflict")

        driver.shift_no += 1
        driver.shift_state = ShiftState.OPEN
        driver.shift_opened_at = now
        driver.position_session_id = actor.auth.id
        driver.position_source = data.position_source
        driver.accepts_offers = False
        driver.last_seen_at = None
        result = OpenedShift(
            shift_no=driver.shift_no,
            shift_state=driver.shift_state,
            selected_vehicle_id=driver.selected_vehicle_id,
            accepts_offers=False,
        )
        command.save(session, now, 200, result.model_dump(mode="json"))
        return result


async def update_shift(
    session: AsyncSession,
    ref: SessionRef,
    key: UUID,
    data: Availability | ShiftNumber,
) -> Availability | ShiftResult:
    """М21 и М22 одинаково прекращают выдачу и закрывают открытое предложение."""
    closing = not isinstance(data, Availability)
    enable = not closing and data.accepts_offers
    async with session.begin():
        actor, driver = await load_driver(session, ref)
        vehicle = None
        if enable and driver.selected_vehicle_id is not None:
            vehicle = await owned_vehicle(
                session, driver.id, driver.selected_vehicle_id
            )
        pending = None if enable else await lock_pending_offer(session, driver.id)
        now = await actor.checked_time(session)
        operation = "shift.close" if closing else "shift.availability"
        command = Command(actor.user.id, operation, key, data.model_dump())
        if saved := await command.replay(session):
            model = ShiftResult if closing else Availability
            return model.model_validate(saved.response_body)
        require_shift(driver, data.shift_no)
        if enable:
            if driver.shift_state != ShiftState.OPEN:
                raise ServiceError("shift_conflict")
            require_approved(driver)
            require_available(vehicle)
        driver.accepts_offers = enable
        if pending:
            order, offer = pending
            await finish_offer(
                session,
                order,
                offer,
                driver,
                now,
                OfferOutcome.REVOKED,
                actor_id=actor.user.id,
            )
        if closing:
            driver.shift_state = ShiftState.CLOSING
            await finish_closing(session, driver)
            result = ShiftResult(
                shift_no=driver.shift_no, shift_state=driver.shift_state
            )
        else:
            result = Availability(
                shift_no=driver.shift_no, accepts_offers=driver.accepts_offers
            )
        command.save(session, now, 200, result.model_dump(mode="json"))
        return result
