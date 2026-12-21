from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, enum_check, enum_values, measure_check
from app.dispatch.rules import MAX_SEARCH_ROUNDS
from app.orders.rules import (
    ACTIVE_STATUSES,
    INITIAL_STATUS,
    AssignmentKind,
    DispatcherReason,
    OrderStatus,
)


class TripTerms:
    """Снимок условий одинаков для расчёта и зарегистрированного заказа."""

    pickup_address: Mapped[str]
    pickup_lat: Mapped[float]
    pickup_lon: Mapped[float]
    dropoff_address: Mapped[str]
    dropoff_lat: Mapped[float]
    dropoff_lon: Mapped[float]
    distance_m: Mapped[Decimal]
    duration_s: Mapped[Decimal]
    price_rub: Mapped[int]
    tariff_version: Mapped[str]

    def snapshot(self) -> dict:
        return {
            "pickup_address": self.pickup_address,
            "pickup_lat": self.pickup_lat,
            "pickup_lon": self.pickup_lon,
            "dropoff_address": self.dropoff_address,
            "dropoff_lat": self.dropoff_lat,
            "dropoff_lon": self.dropoff_lon,
            "distance_m": self.distance_m,
            "duration_s": self.duration_s,
            "price_rub": self.price_rub,
            "tariff_version": self.tariff_version,
        }


def trip_checks() -> tuple[CheckConstraint, ...]:
    return (
        CheckConstraint(
            "pickup_lat BETWEEN -90 AND 90 AND pickup_lon BETWEEN -180 AND 180 "
            "AND dropoff_lat BETWEEN -90 AND 90 AND dropoff_lon BETWEEN -180 AND 180",
            name="coordinates",
        ),
        CheckConstraint(
            "pickup_lat <> dropoff_lat OR pickup_lon <> dropoff_lon",
            name="distinct_points",
        ),
        measure_check("distance_m"),
        measure_check("duration_s"),
        CheckConstraint("price_rub >= 0", name="price"),
    )


class TripQuote(TripTerms, Base):
    __tablename__ = "trip_quotes"
    __table_args__ = (
        *trip_checks(),
        UniqueConstraint("id", "passenger_id"),
        CheckConstraint("expires_at > created_at", name="expires"),
        measure_check("pickup_eta_s"),
    )

    id: Mapped[int] = mapped_column(Identity(), primary_key=True)
    passenger_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime]
    expires_at: Mapped[datetime]
    route_geometry: Mapped[dict] = mapped_column(JSONB)
    pickup_eta_s: Mapped[Decimal | None]


_ACTIVE = f"status IN {enum_values(ACTIVE_STATUSES)}"


class Order(TripTerms, Base):
    __tablename__ = "orders"
    __table_args__ = (
        *trip_checks(),
        ForeignKeyConstraint(
            ["quote_id", "passenger_id"], ["trip_quotes.id", "trip_quotes.passenger_id"]
        ),
        enum_check("status", OrderStatus),
        enum_check("dispatcher_reason", DispatcherReason),
        CheckConstraint("version > 0", name="version"),
        CheckConstraint(f"round_no BETWEEN 1 AND {MAX_SEARCH_ROUNDS}", name="round_no"),
        CheckConstraint("last_position >= 0 AND routing_retries >= 0", name="progress"),
        CheckConstraint(
            f"({_ACTIVE}) = (finished_at IS NULL) AND "
            "(finished_at IS NULL) = (finish_reason IS NULL) AND "
            "(finished_at IS NULL OR (finished_at >= created_at AND dispatcher_reason IS NULL))",
            name="finish",
        ),
        CheckConstraint(
            "(status IN ('in_trip', 'completed', 'interrupted')) = (trip_started_at IS NOT NULL) "
            "AND (trip_started_at IS NULL OR trip_started_at >= created_at) "
            "AND (finished_at IS NULL OR trip_started_at IS NULL OR finished_at >= trip_started_at)",
            name="trip",
        ),
        Index(
            "uq_orders_active_passenger",
            "passenger_id",
            unique=True,
            postgresql_where=text(_ACTIVE),
        ),
        Index(None, "passenger_id", "created_at", "id"),
        Index(
            None,
            "retry_at",
            "created_at",
            "id",
            postgresql_where=text("status = 'searching'"),
        ),
    )

    id: Mapped[int] = mapped_column(Identity(), primary_key=True)
    passenger_id: Mapped[int]
    quote_id: Mapped[int] = mapped_column(unique=True)
    status: Mapped[str] = mapped_column(server_default=INITIAL_STATUS)
    version: Mapped[int] = mapped_column(server_default="1")
    created_at: Mapped[datetime]
    trip_started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    finish_reason: Mapped[str | None]
    round_no: Mapped[int] = mapped_column(server_default="1")
    candidate_queue: Mapped[list[dict] | None] = mapped_column(JSONB(none_as_null=True))
    last_position: Mapped[int] = mapped_column(server_default="0")
    routing_retries: Mapped[int] = mapped_column(server_default="0")
    retry_at: Mapped[datetime | None]
    dispatcher_reason: Mapped[str | None]


class Assignment(Base):
    __tablename__ = "assignments"
    __table_args__ = (
        UniqueConstraint("id", "order_id"),
        ForeignKeyConstraint(
            ["accepted_offer_id", "order_id", "driver_id", "vehicle_id"],
            [
                "driver_offers.id",
                "driver_offers.order_id",
                "driver_offers.driver_id",
                "driver_offers.vehicle_id",
            ],
        ),
        enum_check("kind", AssignmentKind),
        CheckConstraint(
            "(kind = 'current') = (current_since IS NOT NULL) "
            "AND (current_since IS NULL OR current_since >= assigned_at) "
            "AND (arrived_at IS NULL OR (current_since IS NOT NULL AND arrived_at >= current_since))",
            name="current",
        ),
        CheckConstraint(
            "(ended_at IS NULL) = (end_reason IS NULL) AND "
            "(ended_at IS NULL OR ended_at >= coalesce(arrived_at, current_since, assigned_at))",
            name="end",
        ),
        measure_check("initial_eta_s"),
        measure_check("latest_eta_s"),
        CheckConstraint(
            "(initial_eta_s IS NULL) = (initial_eta_as_of IS NULL)",
            name="initial_eta_pair",
        ),
        CheckConstraint(
            "(latest_eta_s IS NULL) = (eta_updated_at IS NULL)", name="latest_eta_pair"
        ),
        Index(
            "uq_assignments_active_order",
            "order_id",
            unique=True,
            postgresql_where=text("ended_at IS NULL"),
        ),
        Index(
            "uq_assignments_active_driver_kind",
            "driver_id",
            "kind",
            unique=True,
            postgresql_where=text("ended_at IS NULL"),
        ),
        Index(
            "uq_assignments_active_vehicle_kind",
            "vehicle_id",
            "kind",
            unique=True,
            postgresql_where=text("ended_at IS NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(Identity(), primary_key=True)
    order_id: Mapped[int]
    driver_id: Mapped[int]
    vehicle_id: Mapped[int]
    accepted_offer_id: Mapped[int] = mapped_column(unique=True)
    kind: Mapped[str]
    assigned_at: Mapped[datetime]
    current_since: Mapped[datetime | None]
    arrived_at: Mapped[datetime | None]
    ended_at: Mapped[datetime | None]
    end_reason: Mapped[str | None]
    driver_name: Mapped[str] = mapped_column(String(100))
    plate: Mapped[str]
    make: Mapped[str]
    model: Mapped[str]
    color: Mapped[str]
    initial_eta_s: Mapped[Decimal | None]
    initial_eta_as_of: Mapped[datetime | None]
    latest_eta_s: Mapped[Decimal | None]
    eta_updated_at: Mapped[datetime | None]


class EventType(StrEnum):
    CREATED = "created"
    OFFER_SENT = "offer_sent"
    OFFER_DECLINED = "offer_declined"
    OFFER_EXPIRED = "offer_expired"
    OFFER_REVOKED = "offer_revoked"
    ASSIGNED = "assigned"
    PICKUP_STARTED = "pickup_started"
    ARRIVED = "arrived"
    TRIP_STARTED = "trip_started"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    UNFULFILLED = "unfulfilled"
    INTERRUPTED = "interrupted"
    REVIEW_REQUESTED = "review_requested"
    REPORT_REJECTED = "report_rejected"
    SEARCH_RESTARTED = "search_restarted"
    SEARCH_RESUMED = "search_resumed"


class OrderEvent(Base):
    __tablename__ = "order_events"
    __table_args__ = (
        UniqueConstraint("order_id", "sequence"),
        ForeignKeyConstraint(
            ["offer_id", "order_id"], ["driver_offers.id", "driver_offers.order_id"]
        ),
        ForeignKeyConstraint(
            ["assignment_id", "order_id"], ["assignments.id", "assignments.order_id"]
        ),
        enum_check("from_status", OrderStatus),
        enum_check("to_status", OrderStatus),
        enum_check("event_type", EventType),
        CheckConstraint(
            "sequence > 0 AND (sequence = 1) = (from_status IS NULL) "
            "AND (sequence = 1) = (event_type = 'created') "
            "AND (sequence <> 1 OR to_status = 'searching')",
            name="sequence",
        ),
    )

    id: Mapped[int] = mapped_column(Identity(), primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"))
    sequence: Mapped[int]
    event_type: Mapped[str]
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    from_status: Mapped[str | None]
    to_status: Mapped[str]
    reason: Mapped[str | None]
    occurred_at: Mapped[datetime]
    offer_id: Mapped[int | None]
    assignment_id: Mapped[int | None]
    evidence: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
