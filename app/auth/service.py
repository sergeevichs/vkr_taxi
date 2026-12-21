import hashlib
import hmac
import secrets
from dataclasses import dataclass, field
from datetime import datetime
from math import ceil
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.identity import load_actor, session_by_token
from app.auth.models import AuthSession, OtpChallenge, OtpPurpose
from app.auth.schemas import (
    Account,
    LoginResult,
    OtpIssued,
    OtpRequest,
    OtpVerification,
    Tokens,
)
from app.auth.tokens import SessionRef, demo_code, mobile_tokens, otp_hash, token_hash
from app.core.config import settings
from app.core.errors import ServiceError
from app.core.policy import (
    DISPATCHER_SESSION_TTL,
    MOBILE_SESSION_TTL,
    OTP_MAX_ATTEMPTS,
    OTP_RESEND_DELAY,
    OTP_TTL,
    is_expired,
)
from app.db.clock import database_time
from app.db.commands import Command
from app.drivers.access import profile_for_user
from app.drivers.rules import ShiftState
from app.orders.obligations import active_order_id, has_assignment, pending_offer
from app.users.models import AccountType, User
from app.users.validation import normalize_name


@dataclass(frozen=True)
class DispatcherLogin:
    token: str = field(repr=False)
    expires_at: datetime


async def _account(session: AsyncSession, user: User) -> Account:
    profile = await profile_for_user(session, user.id)
    return Account(
        id=user.id,
        name=user.name,
        phone=user.phone,
        account_type=user.account_type,
        driver_profile_id=profile.id if profile else None,
        driver_review_status=profile.review_status if profile else None,
    )


async def _lock_phone(session: AsyncSession, phone: str, purpose: OtpPurpose) -> None:
    digest = hashlib.blake2b(f"{purpose}:{phone}".encode(), digest_size=8).digest()
    key = int.from_bytes(digest, "big", signed=True)
    await session.execute(select(func.pg_advisory_xact_lock(key)))


async def _login_user(
    session: AsyncSession, phone: str, purpose: OtpPurpose
) -> User | None:
    user = await session.scalar(
        select(User)
        .where(User.phone == phone)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    if user is not None and not user.is_active:
        raise ServiceError("account_inactive")
    dispatcher = user is not None and user.account_type == AccountType.DISPATCHER
    if dispatcher != (purpose == OtpPurpose.DISPATCHER):
        raise ServiceError("role_forbidden")
    return user


async def _latest(
    session: AsyncSession, phone: str, purpose: OtpPurpose
) -> OtpChallenge | None:
    # Не фильтровать по attempts или used_at: исчерпание нового кода не оживляет старый.
    return await session.scalar(
        select(OtpChallenge)
        .where(OtpChallenge.phone == phone, OtpChallenge.purpose == purpose)
        .order_by(OtpChallenge.issued_at.desc(), OtpChallenge.id.desc())
        .limit(1)
        .execution_options(populate_existing=True)
    )


async def request_otp(
    session: AsyncSession, data: OtpRequest, purpose: OtpPurpose
) -> OtpIssued:
    if data.phone not in settings.demo_otp_phones:
        raise ServiceError("role_forbidden")
    async with session.begin():
        await _lock_phone(session, data.phone, purpose)
        await _login_user(session, data.phone, purpose)
        previous = await _latest(session, data.phone, purpose)
        now = await database_time(session)
        if previous is not None:
            resend_at = previous.issued_at + OTP_RESEND_DELAY
            if now < resend_at:
                raise ServiceError(
                    "rate_limited",
                    retry_after=ceil((resend_at - now).total_seconds()),
                    details={"resend_at": resend_at},
                )
        challenge = OtpChallenge(
            phone=data.phone,
            purpose=purpose,
            issued_at=now,
            expires_at=now + OTP_TTL,
            code_hash="",
        )
        session.add(challenge)
        await session.flush()
        challenge.code_hash = otp_hash(challenge.id, demo_code(challenge))
        return OtpIssued(
            challenge_id=challenge.id,
            server_time=now,
            expires_at=challenge.expires_at,
            resend_at=now + OTP_RESEND_DELAY,
        )


def _require_valid_code(
    challenge: OtpChallenge | None, challenge_id: int, now: datetime
) -> OtpChallenge:
    if (
        challenge is None
        or challenge.id != challenge_id
        or challenge.attempts >= OTP_MAX_ATTEMPTS
        or challenge.used_at is not None
        or is_expired(now, challenge.expires_at)
        or challenge.phone not in settings.demo_otp_phones
    ):
        raise ServiceError("otp_invalid")
    return challenge


async def console_code(session: AsyncSession, challenge_id: int) -> str:
    """Для локальной команды оператора. Не подключать к HTTP."""
    async with session.begin():
        item = await session.get(OtpChallenge, challenge_id)
        if item is None:
            raise ServiceError("otp_invalid")
        latest = await _latest(session, item.phone, OtpPurpose(item.purpose))
        challenge = _require_valid_code(
            latest, challenge_id, await database_time(session)
        )
        code = demo_code(challenge)
        if not hmac.compare_digest(challenge.code_hash, otp_hash(challenge.id, code)):
            raise ServiceError("otp_invalid")
        return code


async def _start_session(
    session: AsyncSession,
    user: User | None,
    challenge: OtpChallenge,
    name: str | None,
    now: datetime,
) -> LoginResult | DispatcherLogin:
    purpose = OtpPurpose(challenge.purpose)
    if user is None:
        if not name or not name.strip():
            raise ServiceError("name_required")
        try:
            name = normalize_name(name)
        except ValueError:
            raise ServiceError("invalid_input") from None
        user = User(phone=challenge.phone, name=name)
        session.add(user)
        await session.flush()

    token = secrets.token_urlsafe(32)
    ttl = MOBILE_SESSION_TTL if purpose == OtpPurpose.MOBILE else DISPATCHER_SESSION_TTL
    auth = AuthSession(
        user_id=user.id,
        refresh_token_hash=token_hash(token, purpose),
        created_at=now,
        expires_at=now + ttl,
    )
    session.add(auth)
    challenge.used_at = now
    await session.flush()
    if purpose == OtpPurpose.DISPATCHER:
        return DispatcherLogin(token, auth.expires_at)
    return LoginResult(
        account=await _account(session, user), tokens=mobile_tokens(auth, token, now)
    )


async def verify_otp(
    session: AsyncSession, data: OtpVerification, purpose: OtpPurpose
) -> LoginResult | DispatcherLogin:
    async with session.begin():
        # М02 передаёт только ID. До блокировки узнаём неизменяемый ключ пары.
        phone = await session.scalar(
            select(OtpChallenge.phone).where(
                OtpChallenge.id == data.challenge_id, OtpChallenge.purpose == purpose
            )
        )
        if phone is None:
            raise ServiceError("otp_invalid")
        await _lock_phone(session, phone, purpose)
        user = await _login_user(session, phone, purpose)
        latest = await _latest(session, phone, purpose)
        now = await database_time(session)
        challenge = _require_valid_code(latest, data.challenge_id, now)
        if len(data.code) == 6 and hmac.compare_digest(
            challenge.code_hash, otp_hash(challenge.id, data.code)
        ):
            return await _start_session(session, user, challenge, data.name, now)
        challenge.attempts += 1
    # Расход неверной попытки зафиксирован до ответа с ошибкой.
    raise ServiceError("otp_invalid")


async def refresh(session: AsyncSession, token: str) -> Tokens:
    async with session.begin():
        ref = await session_by_token(session, token, OtpPurpose.MOBILE)
        actor = await load_actor(session, ref)
        now = await actor.checked_time(session)
        return mobile_tokens(actor.auth, token, now)


async def current_account(session: AsyncSession, ref: SessionRef) -> Account:
    async with session.begin():
        actor = await load_actor(session, ref, lock=False)
        await actor.checked_time(session)
        return await _account(session, actor.user)


async def _logout(session: AsyncSession, ref: SessionRef, role: AccountType) -> None:
    actor = await load_actor(session, ref, account_type=role)
    actor.auth.revoked_at = await actor.checked_time(session)


async def logout(session: AsyncSession, ref: SessionRef) -> None:
    async with session.begin():
        await _logout(session, ref, AccountType.PERSONAL)


async def dispatcher_logout(session: AsyncSession, token: str) -> None:
    async with session.begin():
        ref = await session_by_token(session, token, OtpPurpose.DISPATCHER)
        await _logout(session, ref, AccountType.DISPATCHER)


async def deactivate(session: AsyncSession, ref: SessionRef, key: UUID) -> None:
    async with session.begin():
        actor = await load_actor(session, ref)
        profile = await profile_for_user(session, actor.user.id, lock=True)
        now = await actor.checked_time(session)
        command = Command(actor.user.id, "account.deactivate", key, {})
        if await command.replay(session):
            return
        if await active_order_id(session, actor.user.id) is not None:
            raise ServiceError("active_order_exists")
        if profile is not None and (
            profile.shift_state != ShiftState.CLOSED
            or await has_assignment(session, profile.id)
            or await pending_offer(session, profile.id) is not None
        ):
            raise ServiceError("shift_conflict")
        actor.user.is_active = False
        await session.execute(
            update(AuthSession)
            .where(
                AuthSession.user_id == actor.user.id, AuthSession.revoked_at.is_(None)
            )
            .values(revoked_at=now)
        )
        command.save(session, now, 204, None)
