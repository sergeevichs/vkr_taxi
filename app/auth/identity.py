from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import AuthSession, OtpPurpose
from app.auth.tokens import SessionRef, token_hash
from app.core.errors import ServiceError
from app.core.policy import is_expired
from app.db.clock import database_time
from app.users.models import AccountType, User


@dataclass(frozen=True)
class Actor:
    user: User
    auth: AuthSession
    access_until: datetime

    async def checked_time(self, session: AsyncSession) -> datetime:
        """Вызывать после последней блокировки команды."""
        now = await database_time(session)
        if is_expired(now, self.access_until) or not session_active(self.auth, now):
            raise ServiceError("session_invalid")
        return now


def session_active(auth: AuthSession, now: datetime) -> bool:
    return auth.revoked_at is None and not is_expired(now, auth.expires_at)


async def session_by_token(
    session: AsyncSession, token: str, purpose: OtpPurpose
) -> SessionRef:
    auth = await session.scalar(
        select(AuthSession).where(
            AuthSession.refresh_token_hash == token_hash(token, purpose)
        )
    )
    if auth is None:
        raise ServiceError("session_invalid")
    return SessionRef(auth.user_id, auth.id, auth.expires_at)


async def load_actor(
    session: AsyncSession,
    ref: SessionRef,
    *,
    account_type: AccountType = AccountType.PERSONAL,
    related_user_ids: tuple[int, ...] = (),
    lock: bool = True,
) -> Actor:
    """Сначала пользователи по ID, затем сессия. Срок проверяется в checked_time."""
    by_id = await participants(session, {ref.user_id, *related_user_ids}, lock=lock)
    auth_query = select(AuthSession).where(
        AuthSession.id == ref.session_id, AuthSession.user_id == ref.user_id
    )
    if lock:
        auth_query = auth_query.with_for_update(key_share=True)
    user = by_id.get(ref.user_id)
    auth = await session.scalar(auth_query.execution_options(populate_existing=True))
    if user is None or auth is None or auth.revoked_at is not None:
        raise ServiceError("session_invalid")
    if not user.is_active:
        raise ServiceError("account_inactive")
    if user.account_type != account_type:
        raise ServiceError("role_forbidden")
    return Actor(user, auth, ref.expires_at)


async def participants(
    session: AsyncSession, user_ids: set[int], *, lock: bool = True
) -> dict[int, User]:
    users = select(User).where(User.id.in_(user_ids)).order_by(User.id)
    if lock:
        users = users.with_for_update(key_share=True)
    return {
        user.id: user
        for user in await session.scalars(
            users.execution_options(populate_existing=True)
        )
    }
