import re
from datetime import datetime
from typing import Annotated

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    field_validator,
)

from app.api.common import MAX_ID, CommandInput, PositiveID
from app.drivers.rules import PositionSource, PositionStatus, ReviewStatus, ShiftState
from app.geo.schemas import LineString, TripPlace
from app.orders.rules import AssignmentKind
from app.orders.schemas import Trip
from app.users.validation import normalize_name

_LETTERS = "АВЕКМНОРСТУХ"
_TO_CYRILLIC = str.maketrans("ABEKMHOPCTYX", _LETTERS)
_PLATE = re.compile(rf"[{_LETTERS}][0-9]{{3}}[{_LETTERS}]{{2}}[0-9]{{2,3}}")


class ProfileSubmission(CommandInput):
    name: str

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        return normalize_name(value)


class VehicleSubmission(CommandInput):
    plate: str
    make: str
    model: str
    color: str

    @field_validator("plate")
    @classmethod
    def normalize_plate(cls, value: str) -> str:
        plate = "".join(value.split()).upper().translate(_TO_CYRILLIC)
        if not _PLATE.fullmatch(plate):
            raise ValueError("Укажите госномер с регионом")
        return plate

    @field_validator("make", "model", "color")
    @classmethod
    def nonempty(cls, value: str) -> str:
        if not value.strip() or "\0" in value:
            raise ValueError("Заполните сведения о машине")
        return value.strip()


class VehicleSelection(CommandInput):
    vehicle_id: PositiveID


class Review(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)
    review_status: ReviewStatus
    submission_no: int
    rejection_reason: str | None


class Profile(Review):
    driver_id: int
    name: str
    selected_vehicle_id: int | None


class MyProfile(BaseModel):
    profile: Profile | None


class VehicleInfo(Review):
    vehicle_id: int = Field(validation_alias="id")
    plate: str
    make: str
    model: str
    color: str
    is_serviceable: bool


class VehicleList(BaseModel):
    items: list[VehicleInfo]


class OpenShift(CommandInput):
    position_source: PositionSource
    expected_vehicle_id: PositiveID
    expected_shift_no: Annotated[StrictInt, Field(ge=0, le=MAX_ID)]


class ShiftNumber(CommandInput):
    shift_no: PositiveID


class Availability(ShiftNumber):
    accepts_offers: StrictBool


class ShiftResult(BaseModel):
    shift_no: int
    shift_state: ShiftState


class OpenedShift(ShiftResult):
    selected_vehicle_id: int
    accepts_offers: bool


class PositionUpdate(ShiftNumber):
    source: PositionSource
    message_no: PositiveID
    measured_at: datetime
    latitude: Annotated[StrictFloat, Field(ge=-90, le=90)]
    longitude: Annotated[StrictFloat, Field(ge=-180, le=180)]
    accuracy_m: Annotated[StrictFloat, Field(ge=0)]
    claim_source: StrictBool = False

    @field_validator("measured_at", mode="before")
    @classmethod
    def require_utc(cls, value: object) -> object:
        if not isinstance(value, str) or not re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?Z",
            value,
        ):
            raise ValueError("Укажите момент измерения в UTC с суффиксом Z")
        return value


class PositionResult(BaseModel):
    accepted: bool
    last_message_no: int | None
    server_time: datetime


class Offer(BaseModel):
    offer_id: int
    order_id: int
    version: int
    pickup: TripPlace
    dropoff: TripPlace
    price_rub: int
    pickup_eta_s: float
    sent_at: datetime
    expires_at: datetime


class DriverJob(Trip):
    assignment_id: int
    kind: AssignmentKind
    vehicle_id: int
    assigned_at: datetime
    current_since: datetime | None
    arrived_at: datetime | None
    no_show_available_at: datetime | None
    allowed_actions: list[str]
    route_geometry: LineString


class DriverState(ShiftResult):
    server_time: datetime
    position_source: PositionSource | None
    can_send_position: bool
    can_claim_position: bool
    selected_vehicle_id: int | None
    accepts_offers: bool
    has_contact: bool
    last_message_no: int | None
    position_status: PositionStatus
    last_measured_at: datetime | None
    current: DriverJob | None
    next: DriverJob | None
    offer: Offer | None
