from datetime import datetime, timedelta
from enum import StrEnum

from app.core.policy import CONTACT_MAX_AGE, POSITION_MAX_AGE

MAX_ACCURACY_M = 50


class ReviewStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class ShiftState(StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    CLOSING = "closing"


class PositionSource(StrEnum):
    DEVICE = "device"
    SIMULATOR = "simulator"


class PositionStatus(StrEnum):
    MISSING = "missing"
    STALE = "stale"
    INACCURATE = "inaccurate"
    USABLE = "usable"


def contact_window(now: datetime) -> tuple[datetime, datetime]:
    return now - CONTACT_MAX_AGE, now


def has_contact(now: datetime, last_seen_at: datetime | None) -> bool:
    start, end = contact_window(now)
    return last_seen_at is not None and start <= last_seen_at <= end


def position_status(
    now: datetime, measured_at: datetime | None, accuracy_m: float | None
) -> PositionStatus:
    if measured_at is None or accuracy_m is None:
        return PositionStatus.MISSING
    if not timedelta(0) <= now - measured_at <= POSITION_MAX_AGE:
        return PositionStatus.STALE
    if not 0 <= accuracy_m <= MAX_ACCURACY_M:
        return PositionStatus.INACCURATE
    return PositionStatus.USABLE


def vehicle_available(status: ReviewStatus, serviceable: bool) -> bool:
    return status == ReviewStatus.APPROVED and serviceable
