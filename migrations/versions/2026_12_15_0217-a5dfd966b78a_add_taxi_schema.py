"""add taxi schema

Revision ID: a5dfd966b78a
Revises: 71d941812b6e
Create Date: 2026-12-15 02:17:02.750527+00:00

"""

import csv
import re
from collections.abc import Sequence
from pathlib import Path

import sqlalchemy as sa
from alembic import context, op
from alembic.util import CommandError
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "a5dfd966b78a"
down_revision: str | Sequence[str] | None = "71d941812b6e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_SELECTED_VEHICLE_FK = "fk_driver_profiles_selected_vehicle_id_id_vehicles"


def _confirmed_phones(path: str) -> dict[int, str]:
    phones: dict[int, str] = {}
    try:
        with Path(path).open(encoding="utf-8-sig", newline="") as stream:
            rows = csv.reader(stream, strict=True)
            if next(rows, []) != ["id", "phone"]:
                raise ValueError
            for key, phone in rows:
                user_id = int(key)
                if user_id in phones or not re.fullmatch(r"[+]7[0-9]{10}", phone):
                    raise ValueError
                phones[user_id] = phone
    except (OSError, ValueError, csv.Error):
        raise CommandError(
            "Нужен CSV с заголовком id,phone, уникальными ID и "
            "подтверждёнными номерами в формате +7 и десять цифр."
        ) from None
    if len(set(phones.values())) != len(phones):
        raise CommandError("В подтверждённых данных повторяется номер телефона.")
    return phones


def _extend_users() -> None:
    path = context.get_x_argument(as_dictionary=True).get("user_phones_file")
    phones = _confirmed_phones(path) if path else {}
    if context.is_offline_mode():
        if path:
            raise CommandError("Перенос телефонов требует подключения к базе.")
        op.execute("LOCK TABLE users IN ACCESS EXCLUSIVE MODE")
        op.execute(
            "DO $$ BEGIN IF EXISTS (SELECT FROM users) THEN "
            "RAISE EXCEPTION 'Existing users require online migration with user_phones_file'; "
            "END IF; END $$"
        )
    else:
        connection = op.get_bind()
        connection.execute(sa.text("LOCK TABLE users IN ACCESS EXCLUSIVE MODE"))
        ids = set(connection.scalars(sa.text("SELECT id FROM users")))
        if ids != phones.keys():
            raise CommandError(
                "Укажите подтверждённые номера ровно для всех пользователей через "
                "-x user_phones_file=/путь/к/файлу.csv (столбцы id,phone)."
            )

    op.add_column("users", sa.Column("phone", sa.String(12), nullable=True))
    if phones:
        op.get_bind().execute(
            sa.text("UPDATE users SET phone = :phone WHERE id = :id"),
            [{"id": user_id, "phone": phone} for user_id, phone in phones.items()],
        )
    op.alter_column("users", "phone", nullable=False)
    op.add_column(
        "users",
        sa.Column("account_type", sa.Text(), server_default="personal", nullable=False),
    )
    op.add_column(
        "users",
        sa.Column("is_active", sa.Boolean(), server_default=sa.true(), nullable=False),
    )
    op.create_unique_constraint(op.f("uq_users_phone"), "users", ["phone"])
    op.create_check_constraint(
        op.f("ck_users_phone"), "users", "phone ~ '^[+]7[0-9]{10}$'"
    )
    op.create_check_constraint(
        op.f("ck_users_account_type"),
        "users",
        "account_type IN ('dispatcher', 'personal')",
    )


def upgrade() -> None:
    _extend_users()
    op.create_table(
        "otp_challenges",
        sa.Column("id", sa.Integer(), sa.Identity(always=False), nullable=False),
        sa.Column("phone", sa.String(length=12), nullable=False),
        sa.Column("purpose", sa.Text(), nullable=False),
        sa.Column("code_hash", sa.Text(), nullable=False),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "purpose IN ('dispatcher', 'mobile')",
            name=op.f("ck_otp_challenges_purpose"),
        ),
        sa.CheckConstraint("attempts >= 0", name=op.f("ck_otp_challenges_attempts")),
        sa.CheckConstraint(
            "expires_at > issued_at", name=op.f("ck_otp_challenges_expires")
        ),
        sa.CheckConstraint(
            "used_at >= issued_at AND used_at < expires_at",
            name=op.f("ck_otp_challenges_used"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_otp_challenges")),
    )
    op.create_index(
        op.f("ix_otp_challenges_phone_purpose_issued_at_id"),
        "otp_challenges",
        ["phone", "purpose", "issued_at", "id"],
        unique=False,
    )
    op.create_table(
        "auth_sessions",
        sa.Column("id", sa.Integer(), sa.Identity(always=False), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("refresh_token_hash", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "expires_at > created_at", name=op.f("ck_auth_sessions_expires")
        ),
        sa.CheckConstraint(
            "revoked_at >= created_at", name=op.f("ck_auth_sessions_revoked")
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_auth_sessions_user_id_users")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_auth_sessions")),
        sa.UniqueConstraint(
            "refresh_token_hash", name=op.f("uq_auth_sessions_refresh_token_hash")
        ),
    )
    op.create_index(
        op.f("ix_auth_sessions_user_id"), "auth_sessions", ["user_id"], unique=False
    )
    op.create_table(
        "idempotency_records",
        sa.Column("id", sa.Integer(), sa.Identity(always=False), nullable=False),
        sa.Column("actor_id", sa.Integer(), nullable=False),
        sa.Column("operation", sa.Text(), nullable=False),
        sa.Column("request_key", sa.Uuid(), nullable=False),
        sa.Column("request_hash", sa.Text(), nullable=False),
        sa.Column("response_status", sa.Integer(), nullable=False),
        sa.Column(
            "response_body", postgresql.JSONB(astext_type=sa.Text()), nullable=False
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["actor_id"],
            ["users.id"],
            name=op.f("fk_idempotency_records_actor_id_users"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_idempotency_records")),
        sa.UniqueConstraint(
            "actor_id",
            "operation",
            "request_key",
            name=op.f("uq_idempotency_records_actor_id_operation_request_key"),
        ),
    )
    op.create_table(
        "trip_quotes",
        sa.Column("id", sa.Integer(), sa.Identity(always=False), nullable=False),
        sa.Column("passenger_id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "route_geometry", postgresql.JSONB(astext_type=sa.Text()), nullable=False
        ),
        sa.Column("pickup_eta_s", sa.Numeric(), nullable=True),
        sa.Column("pickup_address", sa.Text(), nullable=False),
        sa.Column("pickup_lat", sa.Double(), nullable=False),
        sa.Column("pickup_lon", sa.Double(), nullable=False),
        sa.Column("dropoff_address", sa.Text(), nullable=False),
        sa.Column("dropoff_lat", sa.Double(), nullable=False),
        sa.Column("dropoff_lon", sa.Double(), nullable=False),
        sa.Column("distance_m", sa.Numeric(), nullable=False),
        sa.Column("duration_s", sa.Numeric(), nullable=False),
        sa.Column("price_rub", sa.Integer(), nullable=False),
        sa.Column("tariff_version", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "distance_m >= 0 AND distance_m < 'Infinity'::numeric",
            name=op.f("ck_trip_quotes_distance_m"),
        ),
        sa.CheckConstraint(
            "duration_s >= 0 AND duration_s < 'Infinity'::numeric",
            name=op.f("ck_trip_quotes_duration_s"),
        ),
        sa.CheckConstraint(
            "pickup_eta_s >= 0 AND pickup_eta_s < 'Infinity'::numeric",
            name=op.f("ck_trip_quotes_pickup_eta_s"),
        ),
        sa.CheckConstraint(
            "expires_at > created_at", name=op.f("ck_trip_quotes_expires")
        ),
        sa.CheckConstraint(
            "pickup_lat <> dropoff_lat OR pickup_lon <> dropoff_lon",
            name=op.f("ck_trip_quotes_distinct_points"),
        ),
        sa.CheckConstraint(
            "pickup_lat BETWEEN -90 AND 90 AND pickup_lon BETWEEN -180 AND 180 AND dropoff_lat BETWEEN -90 AND 90 AND dropoff_lon BETWEEN -180 AND 180",
            name=op.f("ck_trip_quotes_coordinates"),
        ),
        sa.CheckConstraint("price_rub >= 0", name=op.f("ck_trip_quotes_price")),
        sa.ForeignKeyConstraint(
            ["passenger_id"],
            ["users.id"],
            name=op.f("fk_trip_quotes_passenger_id_users"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_trip_quotes")),
        sa.UniqueConstraint(
            "id", "passenger_id", name=op.f("uq_trip_quotes_id_passenger_id")
        ),
    )
    op.create_table(
        "driver_profiles",
        sa.Column("id", sa.Integer(), sa.Identity(always=False), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("selected_vehicle_id", sa.Integer(), nullable=True),
        sa.Column("shift_state", sa.Text(), server_default="closed", nullable=False),
        sa.Column("shift_no", sa.Integer(), server_default="0", nullable=False),
        sa.Column("shift_opened_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("position_source", sa.Text(), nullable=True),
        sa.Column("position_session_id", sa.Integer(), nullable=True),
        sa.Column(
            "accepts_offers",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("review_status", sa.Text(), server_default="pending", nullable=False),
        sa.Column("submission_no", sa.Integer(), server_default="1", nullable=False),
        sa.Column("rejection_reason", sa.Text(), nullable=True),
        sa.Column("reviewed_by", sa.Integer(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "(review_status = 'pending') = (reviewed_by IS NULL) AND (reviewed_by IS NULL) = (reviewed_at IS NULL) AND (review_status = 'rejected') = (rejection_reason IS NOT NULL) AND (rejection_reason IS NULL OR btrim(rejection_reason) <> '')",
            name=op.f("ck_driver_profiles_review"),
        ),
        sa.CheckConstraint(
            "(shift_state = 'closed' AND shift_opened_at IS NULL AND position_source IS NULL AND position_session_id IS NULL) OR (shift_state <> 'closed' AND shift_no > 0 AND selected_vehicle_id IS NOT NULL AND shift_opened_at IS NOT NULL AND position_source IS NOT NULL AND position_session_id IS NOT NULL)",
            name=op.f("ck_driver_profiles_shift"),
        ),
        sa.CheckConstraint(
            "NOT accepts_offers OR shift_state = 'open'",
            name=op.f("ck_driver_profiles_accepts_offers"),
        ),
        sa.CheckConstraint(
            "position_source IN ('device', 'simulator')",
            name=op.f("ck_driver_profiles_position_source"),
        ),
        sa.CheckConstraint(
            "review_status IN ('approved', 'pending', 'rejected')",
            name=op.f("ck_driver_profiles_review_status"),
        ),
        sa.CheckConstraint(
            "shift_state IN ('closed', 'closing', 'open')",
            name=op.f("ck_driver_profiles_shift_state"),
        ),
        sa.CheckConstraint(
            "last_seen_at >= shift_opened_at", name=op.f("ck_driver_profiles_last_seen")
        ),
        sa.CheckConstraint("shift_no >= 0", name=op.f("ck_driver_profiles_shift_no")),
        sa.CheckConstraint(
            "submission_no > 0", name=op.f("ck_driver_profiles_submission_no")
        ),
        sa.ForeignKeyConstraint(
            ["position_session_id"],
            ["auth_sessions.id"],
            name=op.f("fk_driver_profiles_position_session_id_auth_sessions"),
        ),
        sa.ForeignKeyConstraint(
            ["reviewed_by"],
            ["users.id"],
            name=op.f("fk_driver_profiles_reviewed_by_users"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_driver_profiles_user_id_users")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_driver_profiles")),
        sa.UniqueConstraint("user_id", name=op.f("uq_driver_profiles_user_id")),
    )
    op.create_table(
        "orders",
        sa.Column("id", sa.Integer(), sa.Identity(always=False), nullable=False),
        sa.Column("passenger_id", sa.Integer(), nullable=False),
        sa.Column("quote_id", sa.Integer(), nullable=False),
        sa.Column("status", sa.Text(), server_default="searching", nullable=False),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("trip_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finish_reason", sa.Text(), nullable=True),
        sa.Column("round_no", sa.Integer(), server_default="1", nullable=False),
        sa.Column(
            "candidate_queue",
            postgresql.JSONB(none_as_null=True, astext_type=sa.Text()),
            nullable=True,
        ),
        sa.Column("last_position", sa.Integer(), server_default="0", nullable=False),
        sa.Column("routing_retries", sa.Integer(), server_default="0", nullable=False),
        sa.Column("retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("dispatcher_reason", sa.Text(), nullable=True),
        sa.Column("pickup_address", sa.Text(), nullable=False),
        sa.Column("pickup_lat", sa.Double(), nullable=False),
        sa.Column("pickup_lon", sa.Double(), nullable=False),
        sa.Column("dropoff_address", sa.Text(), nullable=False),
        sa.Column("dropoff_lat", sa.Double(), nullable=False),
        sa.Column("dropoff_lon", sa.Double(), nullable=False),
        sa.Column("distance_m", sa.Numeric(), nullable=False),
        sa.Column("duration_s", sa.Numeric(), nullable=False),
        sa.Column("price_rub", sa.Integer(), nullable=False),
        sa.Column("tariff_version", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "(status IN ('arrived', 'en_route', 'in_trip', 'searching', 'waiting')) = (finished_at IS NULL) AND (finished_at IS NULL) = (finish_reason IS NULL) AND (finished_at IS NULL OR (finished_at >= created_at AND dispatcher_reason IS NULL))",
            name=op.f("ck_orders_finish"),
        ),
        sa.CheckConstraint(
            "(status IN ('in_trip', 'completed', 'interrupted')) = (trip_started_at IS NOT NULL) AND (trip_started_at IS NULL OR trip_started_at >= created_at) AND (finished_at IS NULL OR trip_started_at IS NULL OR finished_at >= trip_started_at)",
            name=op.f("ck_orders_trip"),
        ),
        sa.CheckConstraint(
            "dispatcher_reason IN ('arrival_check', 'breakdown', 'no_show_check', 'routing_error')",
            name=op.f("ck_orders_dispatcher_reason"),
        ),
        sa.CheckConstraint(
            "distance_m >= 0 AND distance_m < 'Infinity'::numeric",
            name=op.f("ck_orders_distance_m"),
        ),
        sa.CheckConstraint(
            "duration_s >= 0 AND duration_s < 'Infinity'::numeric",
            name=op.f("ck_orders_duration_s"),
        ),
        sa.CheckConstraint(
            "status IN ('arrived', 'cancelled', 'completed', 'en_route', 'in_trip', 'interrupted', 'searching', 'unfulfilled', 'waiting')",
            name=op.f("ck_orders_status"),
        ),
        sa.CheckConstraint(
            "last_position >= 0 AND routing_retries >= 0",
            name=op.f("ck_orders_progress"),
        ),
        sa.CheckConstraint(
            "pickup_lat <> dropoff_lat OR pickup_lon <> dropoff_lon",
            name=op.f("ck_orders_distinct_points"),
        ),
        sa.CheckConstraint(
            "pickup_lat BETWEEN -90 AND 90 AND pickup_lon BETWEEN -180 AND 180 AND dropoff_lat BETWEEN -90 AND 90 AND dropoff_lon BETWEEN -180 AND 180",
            name=op.f("ck_orders_coordinates"),
        ),
        sa.CheckConstraint("price_rub >= 0", name=op.f("ck_orders_price")),
        sa.CheckConstraint("round_no BETWEEN 1 AND 3", name=op.f("ck_orders_round_no")),
        sa.CheckConstraint("version > 0", name=op.f("ck_orders_version")),
        sa.ForeignKeyConstraint(
            ["quote_id", "passenger_id"],
            ["trip_quotes.id", "trip_quotes.passenger_id"],
            name=op.f("fk_orders_quote_id_passenger_id_trip_quotes"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_orders")),
        sa.UniqueConstraint("quote_id", name=op.f("uq_orders_quote_id")),
    )
    op.create_index(
        op.f("ix_orders_passenger_id_created_at_id"),
        "orders",
        ["passenger_id", "created_at", "id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_orders_retry_at_created_at_id"),
        "orders",
        ["retry_at", "created_at", "id"],
        unique=False,
        postgresql_where=sa.text("status = 'searching'"),
    )
    op.create_index(
        "uq_orders_active_passenger",
        "orders",
        ["passenger_id"],
        unique=True,
        postgresql_where=sa.text(
            "status IN ('arrived', 'en_route', 'in_trip', 'searching', 'waiting')"
        ),
    )
    op.create_table(
        "driver_positions",
        sa.Column("driver_id", sa.Integer(), nullable=False),
        sa.Column("shift_no", sa.Integer(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("message_no", sa.Integer(), nullable=False),
        sa.Column("latitude", sa.Double(), nullable=False),
        sa.Column("longitude", sa.Double(), nullable=False),
        sa.Column("accuracy_m", sa.Numeric(), nullable=False),
        sa.Column("measured_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "accuracy_m >= 0 AND accuracy_m < 'Infinity'::numeric",
            name=op.f("ck_driver_positions_accuracy_m"),
        ),
        sa.CheckConstraint(
            "source IN ('device', 'simulator')", name=op.f("ck_driver_positions_source")
        ),
        sa.CheckConstraint(
            "latitude BETWEEN -90 AND 90", name=op.f("ck_driver_positions_latitude")
        ),
        sa.CheckConstraint(
            "longitude BETWEEN -180 AND 180", name=op.f("ck_driver_positions_longitude")
        ),
        sa.CheckConstraint(
            "measured_at <= received_at", name=op.f("ck_driver_positions_measured")
        ),
        sa.CheckConstraint(
            "shift_no > 0 AND message_no > 0", name=op.f("ck_driver_positions_sequence")
        ),
        sa.ForeignKeyConstraint(
            ["driver_id"],
            ["driver_profiles.id"],
            name=op.f("fk_driver_positions_driver_id_driver_profiles"),
        ),
        sa.PrimaryKeyConstraint("driver_id", name=op.f("pk_driver_positions")),
    )
    op.create_table(
        "vehicles",
        sa.Column("id", sa.Integer(), sa.Identity(always=False), nullable=False),
        sa.Column("driver_id", sa.Integer(), nullable=False),
        sa.Column("plate", sa.Text(), nullable=False),
        sa.Column("make", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("color", sa.Text(), nullable=False),
        sa.Column(
            "is_serviceable",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column("service_version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("review_status", sa.Text(), server_default="pending", nullable=False),
        sa.Column("submission_no", sa.Integer(), server_default="1", nullable=False),
        sa.Column("rejection_reason", sa.Text(), nullable=True),
        sa.Column("reviewed_by", sa.Integer(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "(review_status = 'pending') = (reviewed_by IS NULL) AND (reviewed_by IS NULL) = (reviewed_at IS NULL) AND (review_status = 'rejected') = (rejection_reason IS NOT NULL) AND (rejection_reason IS NULL OR btrim(rejection_reason) <> '')",
            name=op.f("ck_vehicles_review"),
        ),
        sa.CheckConstraint(
            "review_status IN ('approved', 'pending', 'rejected')",
            name=op.f("ck_vehicles_review_status"),
        ),
        sa.CheckConstraint(
            "service_version > 0", name=op.f("ck_vehicles_service_version")
        ),
        sa.CheckConstraint("submission_no > 0", name=op.f("ck_vehicles_submission_no")),
        sa.ForeignKeyConstraint(
            ["driver_id"],
            ["driver_profiles.id"],
            name=op.f("fk_vehicles_driver_id_driver_profiles"),
        ),
        sa.ForeignKeyConstraint(
            ["reviewed_by"], ["users.id"], name=op.f("fk_vehicles_reviewed_by_users")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vehicles")),
        sa.UniqueConstraint("id", "driver_id", name=op.f("uq_vehicles_id_driver_id")),
        sa.UniqueConstraint("plate", name=op.f("uq_vehicles_plate")),
    )
    op.create_index(
        op.f("ix_vehicles_driver_id"), "vehicles", ["driver_id"], unique=False
    )
    op.create_foreign_key(
        op.f(_SELECTED_VEHICLE_FK),
        "driver_profiles",
        "vehicles",
        ["selected_vehicle_id", "id"],
        ["id", "driver_id"],
    )
    op.create_table(
        "driver_offers",
        sa.Column("id", sa.Integer(), sa.Identity(always=False), nullable=False),
        sa.Column("order_id", sa.Integer(), nullable=False),
        sa.Column("driver_id", sa.Integer(), nullable=False),
        sa.Column("vehicle_id", sa.Integer(), nullable=False),
        sa.Column("round_no", sa.Integer(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("pickup_eta_s", sa.Numeric(), nullable=False),
        sa.Column("via_dropoff", sa.Boolean(), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("outcome", sa.Text(), server_default="pending", nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "(outcome = 'pending') = (closed_at IS NULL) AND (closed_at IS NULL OR closed_at >= sent_at)",
            name=op.f("ck_driver_offers_closed"),
        ),
        sa.CheckConstraint(
            "outcome IN ('accepted', 'declined', 'expired', 'pending', 'revoked')",
            name=op.f("ck_driver_offers_outcome"),
        ),
        sa.CheckConstraint(
            "pickup_eta_s >= 0 AND pickup_eta_s < 'Infinity'::numeric",
            name=op.f("ck_driver_offers_pickup_eta_s"),
        ),
        sa.CheckConstraint(
            "expires_at > sent_at", name=op.f("ck_driver_offers_expires")
        ),
        sa.CheckConstraint("position > 0", name=op.f("ck_driver_offers_position")),
        sa.CheckConstraint(
            "round_no BETWEEN 1 AND 3", name=op.f("ck_driver_offers_round_no")
        ),
        sa.ForeignKeyConstraint(
            ["order_id"], ["orders.id"], name=op.f("fk_driver_offers_order_id_orders")
        ),
        sa.ForeignKeyConstraint(
            ["vehicle_id", "driver_id"],
            ["vehicles.id", "vehicles.driver_id"],
            name=op.f("fk_driver_offers_vehicle_id_driver_id_vehicles"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_driver_offers")),
        sa.UniqueConstraint(
            "id",
            "order_id",
            "driver_id",
            "vehicle_id",
            name=op.f("uq_driver_offers_id_order_id_driver_id_vehicle_id"),
        ),
        sa.UniqueConstraint(
            "id", "order_id", name=op.f("uq_driver_offers_id_order_id")
        ),
        sa.UniqueConstraint(
            "order_id",
            "round_no",
            "driver_id",
            name=op.f("uq_driver_offers_order_id_round_no_driver_id"),
        ),
        sa.UniqueConstraint(
            "order_id",
            "round_no",
            "position",
            name=op.f("uq_driver_offers_order_id_round_no_position"),
        ),
    )
    op.create_index(
        op.f("ix_driver_offers_expires_at"),
        "driver_offers",
        ["expires_at"],
        unique=False,
        postgresql_where=sa.text("outcome = 'pending'"),
    )
    op.create_index(
        "uq_driver_offers_pending_driver",
        "driver_offers",
        ["driver_id"],
        unique=True,
        postgresql_where=sa.text("outcome = 'pending'"),
    )
    op.create_index(
        "uq_driver_offers_pending_order",
        "driver_offers",
        ["order_id"],
        unique=True,
        postgresql_where=sa.text("outcome = 'pending'"),
    )
    op.create_table(
        "assignments",
        sa.Column("id", sa.Integer(), sa.Identity(always=False), nullable=False),
        sa.Column("order_id", sa.Integer(), nullable=False),
        sa.Column("driver_id", sa.Integer(), nullable=False),
        sa.Column("vehicle_id", sa.Integer(), nullable=False),
        sa.Column("accepted_offer_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("assigned_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("current_since", sa.DateTime(timezone=True), nullable=True),
        sa.Column("arrived_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("end_reason", sa.Text(), nullable=True),
        sa.Column("driver_name", sa.String(length=100), nullable=False),
        sa.Column("plate", sa.Text(), nullable=False),
        sa.Column("make", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("color", sa.Text(), nullable=False),
        sa.Column("initial_eta_s", sa.Numeric(), nullable=True),
        sa.Column("initial_eta_as_of", sa.DateTime(timezone=True), nullable=True),
        sa.Column("latest_eta_s", sa.Numeric(), nullable=True),
        sa.Column("eta_updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "(kind = 'current') = (current_since IS NOT NULL) AND (current_since IS NULL OR current_since >= assigned_at) AND (arrived_at IS NULL OR (current_since IS NOT NULL AND arrived_at >= current_since))",
            name=op.f("ck_assignments_current"),
        ),
        sa.CheckConstraint(
            "initial_eta_s >= 0 AND initial_eta_s < 'Infinity'::numeric",
            name=op.f("ck_assignments_initial_eta_s"),
        ),
        sa.CheckConstraint(
            "kind IN ('current', 'next')", name=op.f("ck_assignments_kind")
        ),
        sa.CheckConstraint(
            "latest_eta_s >= 0 AND latest_eta_s < 'Infinity'::numeric",
            name=op.f("ck_assignments_latest_eta_s"),
        ),
        sa.CheckConstraint(
            "(ended_at IS NULL) = (end_reason IS NULL) AND (ended_at IS NULL OR ended_at >= coalesce(arrived_at, current_since, assigned_at))",
            name=op.f("ck_assignments_end"),
        ),
        sa.CheckConstraint(
            "(initial_eta_s IS NULL) = (initial_eta_as_of IS NULL)",
            name=op.f("ck_assignments_initial_eta_pair"),
        ),
        sa.CheckConstraint(
            "(latest_eta_s IS NULL) = (eta_updated_at IS NULL)",
            name=op.f("ck_assignments_latest_eta_pair"),
        ),
        sa.ForeignKeyConstraint(
            ["accepted_offer_id", "order_id", "driver_id", "vehicle_id"],
            [
                "driver_offers.id",
                "driver_offers.order_id",
                "driver_offers.driver_id",
                "driver_offers.vehicle_id",
            ],
            name=op.f(
                "fk_assignments_accepted_offer_id_order_id_driver_id_vehicle_id_driver_offers"
            ),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_assignments")),
        sa.UniqueConstraint(
            "accepted_offer_id", name=op.f("uq_assignments_accepted_offer_id")
        ),
        sa.UniqueConstraint("id", "order_id", name=op.f("uq_assignments_id_order_id")),
    )
    op.create_index(
        "uq_assignments_active_driver_kind",
        "assignments",
        ["driver_id", "kind"],
        unique=True,
        postgresql_where=sa.text("ended_at IS NULL"),
    )
    op.create_index(
        "uq_assignments_active_order",
        "assignments",
        ["order_id"],
        unique=True,
        postgresql_where=sa.text("ended_at IS NULL"),
    )
    op.create_index(
        "uq_assignments_active_vehicle_kind",
        "assignments",
        ["vehicle_id", "kind"],
        unique=True,
        postgresql_where=sa.text("ended_at IS NULL"),
    )
    op.create_table(
        "order_events",
        sa.Column("id", sa.Integer(), sa.Identity(always=False), nullable=False),
        sa.Column("order_id", sa.Integer(), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("actor_id", sa.Integer(), nullable=True),
        sa.Column("from_status", sa.Text(), nullable=True),
        sa.Column("to_status", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("offer_id", sa.Integer(), nullable=True),
        sa.Column("assignment_id", sa.Integer(), nullable=True),
        sa.Column(
            "evidence",
            postgresql.JSONB(none_as_null=True, astext_type=sa.Text()),
            nullable=True,
        ),
        sa.CheckConstraint(
            "event_type IN ('arrived', 'assigned', 'cancelled', 'completed', 'created', 'interrupted', 'offer_declined', 'offer_expired', 'offer_revoked', 'offer_sent', 'pickup_started', 'report_rejected', 'review_requested', 'search_restarted', 'search_resumed', 'trip_started', 'unfulfilled')",
            name=op.f("ck_order_events_event_type"),
        ),
        sa.CheckConstraint(
            "from_status IN ('arrived', 'cancelled', 'completed', 'en_route', 'in_trip', 'interrupted', 'searching', 'unfulfilled', 'waiting')",
            name=op.f("ck_order_events_from_status"),
        ),
        sa.CheckConstraint(
            "sequence > 0 AND (sequence = 1) = (from_status IS NULL) AND (sequence = 1) = (event_type = 'created') AND (sequence <> 1 OR to_status = 'searching')",
            name=op.f("ck_order_events_sequence"),
        ),
        sa.CheckConstraint(
            "to_status IN ('arrived', 'cancelled', 'completed', 'en_route', 'in_trip', 'interrupted', 'searching', 'unfulfilled', 'waiting')",
            name=op.f("ck_order_events_to_status"),
        ),
        sa.ForeignKeyConstraint(
            ["actor_id"], ["users.id"], name=op.f("fk_order_events_actor_id_users")
        ),
        sa.ForeignKeyConstraint(
            ["assignment_id", "order_id"],
            ["assignments.id", "assignments.order_id"],
            name=op.f("fk_order_events_assignment_id_order_id_assignments"),
        ),
        sa.ForeignKeyConstraint(
            ["offer_id", "order_id"],
            ["driver_offers.id", "driver_offers.order_id"],
            name=op.f("fk_order_events_offer_id_order_id_driver_offers"),
        ),
        sa.ForeignKeyConstraint(
            ["order_id"], ["orders.id"], name=op.f("fk_order_events_order_id_orders")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_order_events")),
        sa.UniqueConstraint(
            "order_id", "sequence", name=op.f("uq_order_events_order_id_sequence")
        ),
    )
    op.create_table(
        "outbox_events",
        sa.Column("id", sa.Integer(), sa.Identity(always=False), nullable=False),
        sa.Column("object_type", sa.Text(), server_default="order", nullable=False),
        sa.Column("order_id", sa.Integer(), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("recipient_id", sa.Integer(), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "object_type = 'order'", name=op.f("ck_outbox_events_object_type")
        ),
        sa.CheckConstraint("attempts >= 0", name=op.f("ck_outbox_events_attempts")),
        sa.ForeignKeyConstraint(
            ["order_id", "sequence"],
            ["order_events.order_id", "order_events.sequence"],
            name=op.f("fk_outbox_events_order_id_sequence_order_events"),
        ),
        sa.ForeignKeyConstraint(
            ["recipient_id"],
            ["users.id"],
            name=op.f("fk_outbox_events_recipient_id_users"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_outbox_events")),
        sa.UniqueConstraint(
            "order_id",
            "sequence",
            "recipient_id",
            name=op.f("uq_outbox_events_order_id_sequence_recipient_id"),
        ),
    )
    op.create_index(
        op.f("ix_outbox_events_next_attempt_at_id"),
        "outbox_events",
        ["next_attempt_at", "id"],
        unique=False,
        postgresql_where=sa.text("published_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f(_SELECTED_VEHICLE_FK), "driver_profiles", type_="foreignkey"
    )
    op.drop_table("outbox_events")
    op.drop_table("order_events")
    op.drop_table("assignments")
    op.drop_table("driver_offers")
    op.drop_table("vehicles")
    op.drop_table("driver_positions")
    op.drop_table("orders")
    op.drop_table("driver_profiles")
    op.drop_table("trip_quotes")
    op.drop_table("idempotency_records")
    op.drop_table("auth_sessions")
    op.drop_table("otp_challenges")
    op.drop_constraint(op.f("ck_users_account_type"), "users", type_="check")
    op.drop_constraint(op.f("ck_users_phone"), "users", type_="check")
    op.drop_constraint(op.f("uq_users_phone"), "users", type_="unique")
    op.drop_column("users", "is_active")
    op.drop_column("users", "account_type")
    op.drop_column("users", "phone")
