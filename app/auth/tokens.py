import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime

from itsdangerous import BadData, URLSafeSerializer

from app.auth.models import AuthSession, OtpChallenge, OtpPurpose
from app.auth.schemas import Tokens
from app.core.config import settings
from app.core.errors import ServiceError
from app.core.policy import ACCESS_TTL


@dataclass(frozen=True)
class SessionRef:
    user_id: int
    session_id: int
    expires_at: datetime


def _secret() -> bytes:
    if settings.auth_secret is None:
        raise ServiceError("temporarily_unavailable")
    return settings.auth_secret.get_secret_value().encode()


def _signer() -> URLSafeSerializer:
    return URLSafeSerializer(
        _secret(),
        salt="taxi-access-v1",
        signer_kwargs={"digest_method": hashlib.sha256},
    )


def mobile_tokens(auth: AuthSession, refresh: str, now: datetime) -> Tokens:
    until = min(now + ACCESS_TTL, auth.expires_at)
    signed = _signer().dumps(
        [auth.user_id, auth.id, until.isoformat(), secrets.token_hex(8)]
    )
    return Tokens(
        access_token=signed,
        access_expires_at=until,
        refresh_token=refresh,
        refresh_expires_at=auth.expires_at,
    )


def read_access(token: str) -> SessionRef:
    if not token or len(token) > 1024:
        raise ServiceError("session_invalid")
    try:
        user_id, session_id, expires_at, _ = _signer().loads(token)
        return SessionRef(user_id, session_id, datetime.fromisoformat(expires_at))
    except (BadData, TypeError, ValueError):
        raise ServiceError("session_invalid") from None


def token_hash(token: str, purpose: OtpPurpose) -> str:
    return hashlib.sha256(f"{purpose}:{token}".encode()).hexdigest()


def demo_code(challenge: OtpChallenge) -> str:
    """Только для закрытой консоли стенда. Код воспроизводится по конкретной выдаче."""
    if challenge.phone not in settings.demo_otp_phones:
        raise ServiceError("role_forbidden")
    timestamp = challenge.issued_at.astimezone(UTC).isoformat()
    seed = f"demo:{challenge.id}:{timestamp}:{challenge.purpose}:{challenge.phone}"
    digest = hmac.digest(_secret(), seed.encode(), "sha256")
    return f"{int.from_bytes(digest, 'big') % 1_000_000:06d}"


def otp_hash(challenge_id: int, code: str) -> str:
    return hmac.new(
        _secret(), f"verify:{challenge_id}:{code}".encode(), "sha256"
    ).hexdigest()
