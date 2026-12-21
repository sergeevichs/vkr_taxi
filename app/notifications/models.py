from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class OutboxEvent(Base):
    __tablename__ = "outbox_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["order_id", "sequence"],
            ["order_events.order_id", "order_events.sequence"],
        ),
        UniqueConstraint("order_id", "sequence", "recipient_id"),
        CheckConstraint("object_type = 'order'", name="object_type"),
        CheckConstraint("attempts >= 0", name="attempts"),
        Index(
            None, "next_attempt_at", "id", postgresql_where=text("published_at IS NULL")
        ),
    )

    id: Mapped[int] = mapped_column(Identity(), primary_key=True)
    object_type: Mapped[str] = mapped_column(server_default="order")
    order_id: Mapped[int]
    sequence: Mapped[int]
    recipient_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    payload: Mapped[dict] = mapped_column(JSONB)
    attempts: Mapped[int] = mapped_column(server_default="0")
    next_attempt_at: Mapped[datetime | None]
    published_at: Mapped[datetime | None]
