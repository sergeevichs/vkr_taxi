import hashlib
import json
from datetime import datetime
from uuid import UUID

from sqlalchemy import ForeignKey, Identity, UniqueConstraint, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.core.errors import ServiceError
from app.db.base import Base


class IdempotencyRecord(Base):
    __tablename__ = "idempotency_records"
    __table_args__ = (UniqueConstraint("actor_id", "operation", "request_key"),)

    id: Mapped[int] = mapped_column(Identity(), primary_key=True)
    actor_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    operation: Mapped[str]
    request_key: Mapped[UUID]
    request_hash: Mapped[str]
    response_status: Mapped[int]
    response_body: Mapped[dict | None] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime]


class Command:
    """Ключ и значимые параметры. Вызывается внутри транзакции под блокировкой пользователя."""

    def __init__(self, actor_id: int, operation: str, key: UUID, params: dict):
        self.actor_id = actor_id
        self.operation = operation
        self.key = key
        data = json.dumps(
            params, sort_keys=True, separators=(",", ":"), allow_nan=False
        )
        self.request_hash = hashlib.sha256(data.encode()).hexdigest()

    async def replay(self, session: AsyncSession) -> IdempotencyRecord | None:
        result = await session.scalar(
            select(IdempotencyRecord).where(
                IdempotencyRecord.actor_id == self.actor_id,
                IdempotencyRecord.operation == self.operation,
                IdempotencyRecord.request_key == self.key,
            )
        )
        if result is not None and result.request_hash != self.request_hash:
            raise ServiceError("idempotency_conflict")
        return result

    def save(
        self, session: AsyncSession, now: datetime, status: int, body: dict | None
    ) -> IdempotencyRecord:
        result = IdempotencyRecord(
            actor_id=self.actor_id,
            operation=self.operation,
            request_key=self.key,
            request_hash=self.request_hash,
            created_at=now,
            response_status=status,
            response_body=body,
        )
        session.add(result)
        return result
