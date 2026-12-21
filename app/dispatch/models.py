from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, enum_check, measure_check
from app.dispatch.rules import MAX_SEARCH_ROUNDS, OfferOutcome

_PENDING = text("outcome = 'pending'")


class DriverOffer(Base):
    __tablename__ = "driver_offers"
    __table_args__ = (
        UniqueConstraint("order_id", "round_no", "position"),
        UniqueConstraint("order_id", "round_no", "driver_id"),
        UniqueConstraint("id", "order_id", "driver_id", "vehicle_id"),
        UniqueConstraint("id", "order_id"),
        ForeignKeyConstraint(
            ["vehicle_id", "driver_id"], ["vehicles.id", "vehicles.driver_id"]
        ),
        enum_check("outcome", OfferOutcome),
        CheckConstraint(f"round_no BETWEEN 1 AND {MAX_SEARCH_ROUNDS}", name="round_no"),
        CheckConstraint("position > 0", name="position"),
        measure_check("pickup_eta_s"),
        CheckConstraint("expires_at > sent_at", name="expires"),
        CheckConstraint(
            "(outcome = 'pending') = (closed_at IS NULL) AND "
            "(closed_at IS NULL OR closed_at >= sent_at)",
            name="closed",
        ),
        Index(
            "uq_driver_offers_pending_order",
            "order_id",
            unique=True,
            postgresql_where=_PENDING,
        ),
        Index(
            "uq_driver_offers_pending_driver",
            "driver_id",
            unique=True,
            postgresql_where=_PENDING,
        ),
        Index(None, "expires_at", postgresql_where=_PENDING),
    )

    id: Mapped[int] = mapped_column(Identity(), primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"))
    driver_id: Mapped[int]
    vehicle_id: Mapped[int]
    round_no: Mapped[int]
    position: Mapped[int]
    pickup_eta_s: Mapped[Decimal]
    via_dropoff: Mapped[bool]
    sent_at: Mapped[datetime]
    expires_at: Mapped[datetime]
    outcome: Mapped[str] = mapped_column(server_default=OfferOutcome.PENDING)
    closed_at: Mapped[datetime | None]
