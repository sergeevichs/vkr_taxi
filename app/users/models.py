from enum import StrEnum

from sqlalchemy import CheckConstraint, Identity, String, true
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, enum_check


class AccountType(StrEnum):
    PERSONAL = "personal"
    DISPATCHER = "dispatcher"


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        enum_check("account_type", AccountType),
        CheckConstraint("phone ~ '^[+]7[0-9]{10}$'", name="phone"),
    )

    id: Mapped[int] = mapped_column(Identity(), primary_key=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    phone: Mapped[str] = mapped_column(String(12), unique=True)
    account_type: Mapped[str] = mapped_column(server_default=AccountType.PERSONAL)
    is_active: Mapped[bool] = mapped_column(server_default=true())
