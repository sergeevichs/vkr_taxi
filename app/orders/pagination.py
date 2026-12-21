"""Общая граница страницы истории пассажира и списка диспетчера."""

from datetime import UTC, datetime

from app.api.common import MAX_ID
from app.core.errors import ServiceError


def order_cursor(created: datetime, order_id: int) -> str:
    return f"{created.astimezone(UTC).isoformat().replace('+00:00', 'Z')}_{order_id}"


def decode_cursor(cursor: str) -> tuple[datetime, int]:
    try:
        stamp, number = cursor.split("_")
        created = datetime.fromisoformat(stamp)
        order_id = int(number)
        if (
            created.tzinfo is None
            or not 0 < order_id <= MAX_ID
            or order_cursor(created, order_id) != cursor
        ):
            raise ValueError
        return created, order_id
    except (ValueError, OverflowError):
        raise ServiceError("invalid_input") from None
