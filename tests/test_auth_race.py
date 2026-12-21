"""T06-01. Конкурентный вход и отзыв доступа, настоящие фиксации PostgreSQL."""

from functools import partial

import pytest
from sqlalchemy import func, select

from app.auth.models import AuthSession, OtpChallenge, OtpPurpose
from app.auth.schemas import LoginResult, OtpIssued, OtpRequest, OtpVerification, Tokens
from app.auth.service import (
    console_code,
    current_account,
    logout,
    refresh,
    request_otp,
    verify_otp,
)
from app.auth.tokens import read_access
from app.core.errors import ServiceError
from app.users.models import User

pytestmark = pytest.mark.usefixtures("demo_auth")
MOBILE = OtpPurpose.MOBILE


async def issue(session):
    issued = await request_otp(session, OtpRequest(phone="+70000000001"), MOBILE)
    code = await console_code(session, issued.challenge_id)
    return OtpVerification(challenge_id=issued.challenge_id, code=code, name="Анна")


async def test_simultaneous_first_request(race):
    run, observer = race
    results = await run(
        *(
            partial(request_otp, data=OtpRequest(phone=phone), purpose=MOBILE)
            for phone in ("+7 (000) 000-00-01", "80000000001")
        )
    )
    assert results.count("rate_limited") == 1
    assert sum(isinstance(result, OtpIssued) for result in results) == 1
    assert await observer.scalar(select(func.count()).select_from(OtpChallenge)) == 1
    assert await observer.scalar(select(func.count()).select_from(User)) == 0


@pytest.mark.parametrize("valid", [(True, True), (False, False), (True, False)])
async def test_last_attempt_is_atomic(race, valid):
    run, observer = race
    correct = await issue(observer)
    wrong = correct.model_copy(update={"code": "wrong", "name": None})
    for _ in range(4):
        with pytest.raises(ServiceError, match="otp_invalid"):
            await verify_otp(observer, wrong, MOBILE)

    results = await run(
        *(
            partial(verify_otp, data=correct if use_code else wrong, purpose=MOBILE)
            for use_code in valid
        )
    )
    successes = sum(isinstance(result, LoginResult) for result in results)
    assert successes <= 1
    if all(valid):
        assert successes == 1
    for use_code, result in zip(valid, results, strict=True):
        if not use_code:
            assert result == "otp_invalid"
    assert results.count("otp_invalid") == 2 - successes
    with pytest.raises(ServiceError, match="otp_invalid"):
        await verify_otp(observer, correct, MOBILE)
    with pytest.raises(ServiceError, match="otp_invalid"):
        await console_code(observer, correct.challenge_id)

    challenge = await observer.get(OtpChallenge, correct.challenge_id)
    assert challenge.attempts == (4 if successes else 5)
    assert (challenge.used_at is not None) == bool(successes)
    for model in (User, AuthSession):
        assert (
            await observer.scalar(select(func.count()).select_from(model)) == successes
        )


async def test_logout_does_not_leave_renewed_access(race):
    run, observer = race
    data = await issue(observer)
    login = await verify_otp(observer, data, MOBILE)
    ref = read_access(login.tokens.access_token)
    secret = login.tokens.refresh_token
    renewed, closed = await run(
        partial(refresh, token=secret), partial(logout, ref=ref)
    )
    assert closed is None
    if isinstance(renewed, Tokens):
        assert renewed.refresh_expires_at == login.tokens.refresh_expires_at
        with pytest.raises(ServiceError, match="session_invalid"):
            await current_account(observer, read_access(renewed.access_token))
    else:
        assert renewed == "session_invalid"
    with pytest.raises(ServiceError, match="session_invalid"):
        await refresh(observer, secret)
    assert (await observer.get(AuthSession, ref.session_id)).revoked_at is not None
