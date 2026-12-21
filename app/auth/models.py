from datetime import datetime
from enum import StrEnum

from sqlalchemy import CheckConstraint, ForeignKey, Identity, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, enum_check


class OtpPurpose(StrEnum):
    MOBILE = "mobile"
    DISPATCHER = "dispatcher"


class OtpChallenge(Base):
    __tablename__ = "otp_challenges"
    __table_args__ = (
        enum_check("purpose", OtpPurpose),
        CheckConstraint("attempts >= 0", name="attempts"),
        CheckConstraint("expires_at > issued_at", name="expires"),
        CheckConstraint("used_at >= issued_at AND used_at < expires_at", name="used"),
        Index(None, "phone", "purpose", "issued_at", "id"),
    )

    id: Mapped[int] = mapped_column(Identity(), primary_key=True)
    phone: Mapped[str] = mapped_column(String(12))
    purpose: Mapped[str]
    code_hash: Mapped[str]
    issued_at: Mapped[datetime]
    expires_at: Mapped[datetime]
    attempts: Mapped[int] = mapped_column(server_default="0")
    used_at: Mapped[datetime | None]


class AuthSession(Base):
    __tablename__ = "auth_sessions"
    __table_args__ = (
        CheckConstraint("expires_at > created_at", name="expires"),
        CheckConstraint("revoked_at >= created_at", name="revoked"),
    )

    id: Mapped[int] = mapped_column(Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    refresh_token_hash: Mapped[str] = mapped_column(unique=True)
    created_at: Mapped[datetime]
    expires_at: Mapped[datetime]
    revoked_at: Mapped[datetime | None]
