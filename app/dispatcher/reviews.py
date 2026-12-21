"""Д05–Д08. Просмотр и решения по заявкам."""

from datetime import datetime
from typing import Literal, Self
from urllib.parse import urlencode
from uuid import UUID

from pydantic import BaseModel, StrictBool, field_validator, model_validator
from sqlalchemy import and_, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.common import MAX_ID, CommandInput, PositiveID
from app.auth.identity import load_actor, session_by_token
from app.auth.models import OtpPurpose
from app.core.errors import ServiceError
from app.db.commands import Command
from app.dispatch.models import DriverOffer
from app.drivers.access import owned_vehicle, profile_for_user
from app.drivers.models import DriverProfile, ReviewFields, Vehicle
from app.drivers.profiles import profile_info, set_serviceability
from app.drivers.rules import ReviewStatus, ShiftState
from app.drivers.schemas import Profile, VehicleInfo
from app.orders.obligations import active_assignments, pending_offers
from app.users.models import AccountType, User

PAGE_SIZE = 20


class ReviewQuery(CommandInput):
    kind: Literal["driver", "vehicle"] = "driver"
    status: ReviewStatus | None = None
    cursor: str | None = None

    @field_validator("cursor")
    @classmethod
    def validate_cursor(cls, value: str | None) -> str | None:
        if value is not None and not (
            value.isascii()
            and value.isdigit()
            and len(value) <= 10
            and 0 < int(value) <= MAX_ID
        ):
            raise ValueError("Неверная страница")
        return value

    def location(self) -> str:
        return "/dispatcher/reviews?" + urlencode(self.model_dump(exclude_none=True))


class ReviewItem(BaseModel):
    name: str
    phone: str
    is_active: bool
    application: Profile | VehicleInfo
    service_version: int | None
    reviewed_by: int | None
    reviewed_at: datetime | None
    can_inspect: bool = False


class ReviewPage(BaseModel):
    now: datetime
    items: list[ReviewItem]
    next_cursor: str | None


class ReviewDecision(CommandInput):
    submission_no: PositiveID
    decision: Literal["approve", "reject"]
    reason: str | None = None

    @model_validator(mode="after")
    def validate_reason(self) -> Self:
        self.reason = (self.reason or "").strip() or None
        if self.reason and "\0" in self.reason:
            raise ValueError("Недопустимый символ")
        if self.decision == "reject" and not self.reason:
            raise ValueError("Укажите причину отказа")
        if self.decision == "approve":
            self.reason = None
        return self


class Serviceability(CommandInput):
    is_serviceable: StrictBool
    expected_service_version: PositiveID


class DecisionResult(BaseModel):
    outcome: str
    location: str


async def check_dispatcher(session: AsyncSession, token: str) -> datetime:
    ref = await session_by_token(session, token, OtpPurpose.DISPATCHER)
    actor = await load_actor(
        session, ref, account_type=AccountType.DISPATCHER, lock=False
    )
    return await actor.checked_time(session)


async def list_reviews(
    session: AsyncSession, token: str, query: ReviewQuery
) -> ReviewPage:
    async with session.begin():
        now = await check_dispatcher(session, token)
        if query.kind == "driver":
            model = DriverProfile
            statement = select(DriverProfile, User, literal(False)).join(
                User, User.id == DriverProfile.user_id
            )
        else:
            model = Vehicle
            statement = (
                select(Vehicle, User, _can_inspect())
                .join(DriverProfile, DriverProfile.id == Vehicle.driver_id)
                .join(User, User.id == DriverProfile.user_id)
            )
        if query.status is not None:
            statement = statement.where(model.review_status == query.status)
        if query.cursor:
            statement = statement.where(model.id > int(query.cursor))
        rows = (
            await session.execute(
                statement.order_by(model.id)
                .limit(PAGE_SIZE + 1)
                .execution_options(populate_existing=True)
            )
        ).all()
        items = [
            ReviewItem(
                name=user.name,
                phone=user.phone,
                is_active=user.is_active,
                application=profile_info(row, user.name)
                if isinstance(row, DriverProfile)
                else VehicleInfo.model_validate(row),
                service_version=row.service_version
                if isinstance(row, Vehicle)
                else None,
                reviewed_by=row.reviewed_by,
                reviewed_at=row.reviewed_at,
                can_inspect=can_inspect,
            )
            for row, user, can_inspect in rows[:PAGE_SIZE]
        ]
        return ReviewPage(
            now=now,
            items=items,
            next_cursor=str(rows[PAGE_SIZE - 1][0].id)
            if len(rows) > PAGE_SIZE
            else None,
        )


def _review(
    target: ReviewFields,
    owner: User,
    decision: ReviewDecision,
    reviewer_id: int,
    now: datetime,
) -> str:
    if (
        target.review_status != ReviewStatus.PENDING
        or target.submission_no != decision.submission_no
    ):
        raise ServiceError("review_conflict")
    if decision.decision == "approve" and not owner.is_active:
        raise ServiceError("account_inactive")
    target.review_status = (
        ReviewStatus.APPROVED
        if decision.decision == "approve"
        else ReviewStatus.REJECTED
    )
    target.reviewed_by = reviewer_id
    target.reviewed_at = now
    target.rejection_reason = decision.reason
    return target.review_status


def _can_inspect():
    return and_(
        Vehicle.review_status == ReviewStatus.APPROVED,
        or_(
            DriverProfile.shift_state == ShiftState.CLOSED,
            DriverProfile.selected_vehicle_id.is_distinct_from(Vehicle.id),
        ),
        ~pending_offers(DriverProfile.id)
        .where(DriverOffer.vehicle_id == Vehicle.id)
        .exists(),
        ~active_assignments(DriverProfile.id, vehicle_id=Vehicle.id).exists(),
    )


async def _inspect_vehicle(
    session: AsyncSession,
    driver: DriverProfile,
    vehicle: Vehicle,
    data: Serviceability,
) -> str:
    if vehicle.service_version != data.expected_service_version:
        raise ServiceError("stale_decision")
    if not await session.scalar(
        select(_can_inspect())
        .select_from(Vehicle)
        .join(DriverProfile, DriverProfile.id == Vehicle.driver_id)
        .where(DriverProfile.id == driver.id, Vehicle.id == vehicle.id)
    ):
        raise ServiceError("vehicle_unavailable")
    set_serviceability(vehicle, data.is_serviceable)
    return "serviceable" if vehicle.is_serviceable else "unserviceable"


async def apply_decision(
    session: AsyncSession,
    token: str,
    key: UUID,
    query: ReviewQuery,
    target_id: int,
    data: ReviewDecision | Serviceability,
) -> DecisionResult:
    if (
        isinstance(target_id, bool)
        or not 0 < target_id <= MAX_ID
        or (isinstance(data, Serviceability) and query.kind != "vehicle")
    ):
        raise ServiceError("invalid_input")
    async with session.begin():
        ref = await session_by_token(session, token, OtpPurpose.DISPATCHER)
        # Узнаём только идентификатор владельца. Решение проверяем под блокировками.
        owner_query = select(DriverProfile.user_id)
        if query.kind == "vehicle":
            owner_query = owner_query.join(
                Vehicle, Vehicle.driver_id == DriverProfile.id
            ).where(Vehicle.id == target_id)
        else:
            owner_query = owner_query.where(DriverProfile.id == target_id)
        owner_id = await session.scalar(owner_query)
        actor = await load_actor(
            session,
            ref,
            account_type=AccountType.DISPATCHER,
            related_user_ids=(owner_id,) if owner_id else (),
        )
        driver = (
            await profile_for_user(session, owner_id, lock=True) if owner_id else None
        )
        target = driver
        if driver and query.kind == "vehicle":
            target = await owned_vehicle(session, driver.id, target_id)
        now = await actor.checked_time(session)
        if driver is None or target is None or target.id != target_id:
            raise ServiceError("not_found")

        operation = (
            "vehicle.serviceability"
            if isinstance(data, Serviceability)
            else f"review.{query.kind}"
        )
        command = Command(
            actor.user.id, operation, key, {"id": target_id, **data.model_dump()}
        )
        if saved := await command.replay(session):
            return DecisionResult.model_validate(saved.response_body)
        if isinstance(data, Serviceability):
            assert isinstance(target, Vehicle)
            outcome = await _inspect_vehicle(session, driver, target, data)
        else:
            owner = await session.get(User, driver.user_id)
            outcome = _review(target, owner, data, actor.user.id, now)
        result = DecisionResult(outcome=outcome, location=query.location())
        command.save(session, now, 303, result.model_dump())
        return result
