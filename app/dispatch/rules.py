from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from math import isfinite

from app.core.policy import is_expired

MAX_PICKUP_S = 1_800
MAX_SEARCH_ROUNDS = 3
DIRECT_SPEED_KMH = 25


class OfferOutcome(StrEnum):
    PENDING = "pending"
    ACCEPTED = "accepted"
    DECLINED = "declined"
    EXPIRED = "expired"
    REVOKED = "revoked"


def can_offer_pickup(eta_s: Decimal | float | None) -> bool:
    return eta_s is not None and isfinite(eta_s) and 0 <= eta_s < MAX_PICKUP_S


def pending_outcome(
    now: datetime, expires_at: datetime, requested: OfferOutcome
) -> OfferOutcome:
    if is_expired(now, expires_at):
        return OfferOutcome.EXPIRED
    if requested in (OfferOutcome.PENDING, OfferOutcome.EXPIRED):
        raise ValueError("Для действующего предложения нужен допустимый исход")
    return requested
