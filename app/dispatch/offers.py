from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.identity import participants
from app.core.policy import is_expired
from app.db import clock
from app.dispatch.models import DriverOffer
from app.dispatch.rules import OfferOutcome, pending_outcome
from app.drivers.access import profile_for_user
from app.drivers.models import DriverProfile
from app.orders.events import record_event
from app.orders.models import EventType, Order
from app.orders.obligations import pending_offer


async def lock_pending_offer(
    session: AsyncSession,
    driver_id: int,
) -> tuple[Order, DriverOffer] | None:
    """Профиль уже заблокирован. Заказ блокируем до предложения."""
    pending = await pending_offer(session, driver_id)
    if pending is None:
        return None
    order = await session.get(
        Order,
        pending.order_id,
        populate_existing=True,
        with_for_update={"key_share": True},
    )
    offer = await session.scalar(
        select(DriverOffer)
        .where(
            DriverOffer.id == pending.id, DriverOffer.outcome == OfferOutcome.PENDING
        )
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    if offer is None:
        return None
    return order, offer


def close_offer(
    offer: DriverOffer, now: datetime, outcome: OfferOutcome
) -> OfferOutcome:
    """У принятого решения приоритет, у открытой строки сначала проверяется срок."""
    if offer.outcome != OfferOutcome.PENDING:
        return OfferOutcome(offer.outcome)
    outcome = pending_outcome(now, offer.expires_at, outcome)
    offer.outcome = outcome
    offer.closed_at = now
    return outcome


async def finish_offer(
    session: AsyncSession,
    order: Order,
    offer: DriverOffer,
    driver: DriverProfile,
    now: datetime,
    outcome: OfferOutcome,
    *,
    actor_id: int | None,
) -> OfferOutcome:
    """Самостоятельное закрытие без назначения. При отмене исход входит в событие отмены."""
    if offer.outcome != OfferOutcome.PENDING:
        return OfferOutcome(offer.outcome)
    outcome = close_offer(offer, now, outcome)
    event_type = {
        OfferOutcome.EXPIRED: EventType.OFFER_EXPIRED,
        OfferOutcome.DECLINED: EventType.OFFER_DECLINED,
        OfferOutcome.REVOKED: EventType.OFFER_REVOKED,
    }[outcome]
    await record_event(
        session,
        order,
        now=now,
        actor_id=None if outcome == OfferOutcome.EXPIRED else actor_id,
        event_type=event_type,
        from_status=order.status,
        recipients={driver.user_id},
        offer=offer,
    )
    return outcome


async def expire_offer(session: AsyncSession, offer_id: int) -> bool:
    async with session.begin():
        uid = await session.scalar(
            select(DriverProfile.user_id)
            .join(DriverOffer, DriverOffer.driver_id == DriverProfile.id)
            .where(
                DriverOffer.id == offer_id, DriverOffer.outcome == OfferOutcome.PENDING
            )
        )
        if uid is None:
            return False
        await participants(session, {uid})
        driver = await profile_for_user(session, uid, lock=True)
        pair = await lock_pending_offer(session, driver.id)
        if not pair or pair[1].id != offer_id:
            return False
        order, offer = pair
        now = await clock.database_time(session)
        if not is_expired(now, offer.expires_at):
            return False
        await finish_offer(
            session, order, offer, driver, now, OfferOutcome.EXPIRED, actor_id=None
        )
        return True
