from datetime import datetime

from pydantic import BaseModel, Field, field_validator

from app.api.common import CommandInput, PositiveID
from app.drivers.rules import ReviewStatus
from app.users.models import AccountType
from app.users.validation import normalize_phone


class OtpRequest(CommandInput):
    phone: str

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, value: str) -> str:
        return normalize_phone(value)


class OtpIssued(BaseModel):
    challenge_id: int
    expires_at: datetime
    resend_at: datetime
    server_time: datetime


class OtpVerification(CommandInput):
    challenge_id: PositiveID
    code: str = Field(repr=False)
    name: str | None = None


class RefreshRequest(CommandInput):
    refresh_token: str = Field(min_length=1, max_length=512, repr=False)


class Account(BaseModel):
    id: int
    name: str
    phone: str
    account_type: AccountType
    driver_profile_id: int | None
    driver_review_status: ReviewStatus | None


class Tokens(BaseModel):
    access_token: str = Field(repr=False)
    access_expires_at: datetime
    refresh_token: str = Field(repr=False)
    refresh_expires_at: datetime


class LoginResult(BaseModel):
    account: Account
    tokens: Tokens
