from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    UniqueConstraint,
    false,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, enum_check, measure_check
from app.drivers.rules import PositionSource, ReviewStatus, ShiftState


class ReviewFields:
    review_status: Mapped[str] = mapped_column(server_default=ReviewStatus.PENDING)
    submission_no: Mapped[int] = mapped_column(server_default="1")
    rejection_reason: Mapped[str | None]
    reviewed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    reviewed_at: Mapped[datetime | None]


def review_checks() -> tuple[CheckConstraint, ...]:
    return (
        enum_check("review_status", ReviewStatus),
        CheckConstraint("submission_no > 0", name="submission_no"),
        CheckConstraint(
            "(review_status = 'pending') = (reviewed_by IS NULL) AND "
            "(reviewed_by IS NULL) = (reviewed_at IS NULL) AND "
            "(review_status = 'rejected') = (rejection_reason IS NOT NULL) AND "
            "(rejection_reason IS NULL OR btrim(rejection_reason) <> '')",
            name="review",
        ),
    )


class DriverProfile(ReviewFields, Base):
    __tablename__ = "driver_profiles"
    __table_args__ = (
        *review_checks(),
        enum_check("shift_state", ShiftState),
        enum_check("position_source", PositionSource),
        CheckConstraint("shift_no >= 0", name="shift_no"),
        CheckConstraint(
            "NOT accepts_offers OR shift_state = 'open'", name="accepts_offers"
        ),
        CheckConstraint(
            "(shift_state = 'closed' AND shift_opened_at IS NULL "
            "AND position_source IS NULL AND position_session_id IS NULL) OR "
            "(shift_state <> 'closed' AND shift_no > 0 AND selected_vehicle_id IS NOT NULL "
            "AND shift_opened_at IS NOT NULL AND position_source IS NOT NULL "
            "AND position_session_id IS NOT NULL)",
            name="shift",
        ),
        CheckConstraint("last_seen_at >= shift_opened_at", name="last_seen"),
        ForeignKeyConstraint(
            ["selected_vehicle_id", "id"],
            ["vehicles.id", "vehicles.driver_id"],
            use_alter=True,
        ),
    )

    id: Mapped[int] = mapped_column(Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), unique=True)
    selected_vehicle_id: Mapped[int | None]
    shift_state: Mapped[str] = mapped_column(server_default=ShiftState.CLOSED)
    shift_no: Mapped[int] = mapped_column(server_default="0")
    shift_opened_at: Mapped[datetime | None]
    position_source: Mapped[str | None]
    position_session_id: Mapped[int | None] = mapped_column(
        ForeignKey("auth_sessions.id")
    )
    accepts_offers: Mapped[bool] = mapped_column(server_default=false())
    last_seen_at: Mapped[datetime | None]


class Vehicle(ReviewFields, Base):
    __tablename__ = "vehicles"
    __table_args__ = (
        *review_checks(),
        UniqueConstraint("id", "driver_id"),
        CheckConstraint("service_version > 0", name="service_version"),
    )

    id: Mapped[int] = mapped_column(Identity(), primary_key=True)
    driver_id: Mapped[int] = mapped_column(ForeignKey("driver_profiles.id"), index=True)
    plate: Mapped[str] = mapped_column(unique=True)
    make: Mapped[str]
    model: Mapped[str]
    color: Mapped[str]
    is_serviceable: Mapped[bool] = mapped_column(server_default=true())
    service_version: Mapped[int] = mapped_column(server_default="1")


class DriverPosition(Base):
    __tablename__ = "driver_positions"
    __table_args__ = (
        enum_check("source", PositionSource),
        CheckConstraint("shift_no > 0 AND message_no > 0", name="sequence"),
        CheckConstraint("latitude BETWEEN -90 AND 90", name="latitude"),
        CheckConstraint("longitude BETWEEN -180 AND 180", name="longitude"),
        CheckConstraint("measured_at <= received_at", name="measured"),
        measure_check("accuracy_m"),
    )

    driver_id: Mapped[int] = mapped_column(
        ForeignKey("driver_profiles.id"), primary_key=True
    )
    shift_no: Mapped[int]
    source: Mapped[str]
    message_no: Mapped[int]
    latitude: Mapped[float]
    longitude: Mapped[float]
    accuracy_m: Mapped[Decimal]
    measured_at: Mapped[datetime]
    received_at: Mapped[datetime]
