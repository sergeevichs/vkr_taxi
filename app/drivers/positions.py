from datetime import datetime
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.identity import session_active
from app.auth.models import AuthSession
from app.auth.tokens import SessionRef
from app.core.errors import ServiceError
from app.drivers.access import current_position, load_driver
from app.drivers.models import DriverPosition, DriverProfile
from app.drivers.rules import PositionStatus, ShiftState, has_contact, position_status
from app.drivers.schemas import PositionResult, PositionUpdate
from app.drivers.shifts import require_shift


def can_claim(
    driver: DriverProfile, sender: AuthSession | None, session_id: int, now: datetime
) -> bool:
    if (
        driver.shift_state == ShiftState.CLOSED
        or session_id == driver.position_session_id
    ):
        return False
    return (
        sender is None
        or not session_active(sender, now)
        or not has_contact(now, driver.last_seen_at or driver.shift_opened_at)
    )


async def update_position(
    session: AsyncSession, ref: SessionRef, data: PositionUpdate
) -> PositionResult:
    async with session.begin():
        actor, driver = await load_driver(session, ref)
        position = await session.get(
            DriverPosition,
            driver.id,
            populate_existing=True,
            with_for_update={"key_share": True},
        )
        now = await actor.checked_time(session)
        require_shift(driver, data.shift_no)
        if driver.position_source != data.source:
            raise ServiceError("shift_conflict")
        transfer = driver.position_session_id != actor.auth.id
        if transfer:
            # Отзыв другой сессии того же пользователя также сериализован по users.
            sender = await session.get(
                AuthSession, driver.position_session_id, populate_existing=True
            )
            if not data.claim_source or not can_claim(
                driver, sender, actor.auth.id, now
            ):
                raise ServiceError("shift_conflict")

        previous = current_position(driver, position)
        if (
            not driver.shift_opened_at <= data.measured_at <= now
            or (
                previous
                and (
                    data.message_no <= previous.message_no
                    or data.measured_at < previous.measured_at
                )
            )
            or (
                transfer
                and position_status(now, data.measured_at, data.accuracy_m)
                != PositionStatus.USABLE
            )
        ):
            return PositionResult(
                accepted=False,
                last_message_no=previous.message_no if previous else None,
                server_time=now,
            )

        if position is None:
            position = DriverPosition(driver_id=driver.id)
            session.add(position)
        position.shift_no = driver.shift_no
        position.source = driver.position_source
        position.message_no = data.message_no
        position.measured_at = data.measured_at
        position.received_at = now
        position.latitude = data.latitude
        position.longitude = data.longitude
        position.accuracy_m = Decimal(str(data.accuracy_m))
        driver.position_session_id = actor.auth.id
        driver.last_seen_at = now
        return PositionResult(
            accepted=True, last_message_no=data.message_no, server_time=now
        )


async def heartbeat(session: AsyncSession, ref: SessionRef, shift_no: int) -> None:
    async with session.begin():
        actor, driver = await load_driver(session, ref)
        now = await actor.checked_time(session)
        require_shift(driver, shift_no)
        if driver.position_session_id != actor.auth.id:
            raise ServiceError("shift_conflict")
        driver.last_seen_at = now
