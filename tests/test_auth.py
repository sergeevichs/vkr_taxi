"""G01, М01–М06, служебный способ Д02–Д04."""

import json
from datetime import datetime, timedelta
from uuid import UUID

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select

from app.auth import identity, service
from app.auth.identity import load_actor, session_by_token
from app.auth.models import AuthSession, OtpChallenge, OtpPurpose
from app.auth.schemas import OtpRequest, OtpVerification
from app.auth.service import DispatcherLogin
from app.core.config import Settings, settings
from app.core.errors import ServiceError
from app.db.commands import IdempotencyRecord
from app.users.models import AccountType, User
from tests.auth_helpers import API, check_error, headers, login, request_login
from tests.factories import MOMENT, add_user

REQUEST = f"{API}/auth/otp/request"
VERIFY = f"{API}/auth/otp/verify"
REFRESH = f"{API}/auth/refresh"
LOGOUT = f"{API}/auth/logout"
ME = f"{API}/me"
DEACTIVATE = f"{ME}/deactivate"


@pytest.mark.parametrize(
    "phone", ["+7 (000) 000-00-01", "80000000001", "70000000001", "0000000001"]
)
def test_phone_variants(phone: str) -> None:
    assert OtpRequest(phone=phone).phone == "+70000000001"


@pytest.mark.parametrize(
    "phone",
    [
        "+80000000001",
        "00440000000000",
        "00x0000001",
        "8(0000000001",
        "++70000000001",
        "",
        None,
        70000000001,
    ],
)
def test_bad_number(phone) -> None:
    with pytest.raises(ValidationError):
        OtpRequest(phone=phone)


async def test_demo_disabled_and_allowlist(client, monkeypatch) -> None:
    assert not Settings.model_fields["demo_otp_phones"].default
    monkeypatch.setattr(settings, "demo_otp_phones", frozenset())
    check_error(
        await client.post(REQUEST, json={"phone": "+70000000001"}),
        403,
        "role_forbidden",
    )
    monkeypatch.setattr(settings, "demo_otp_phones", frozenset({"+70000000002"}))
    check_error(
        await client.post(REQUEST, json={"phone": "+70000000001"}),
        403,
        "role_forbidden",
    )
    monkeypatch.setattr(settings, "auth_secret", None)
    check_error(
        await client.post(REQUEST, json={"phone": "+70000000002"}),
        503,
        "temporarily_unavailable",
    )


@pytest.mark.usefixtures("demo_auth")
class TestAuth:
    async def test_first_login_and_name(
        self, client, test_session_factory, caplog
    ) -> None:
        data = await request_login(client, test_session_factory, 1)
        check_error(await client.post(VERIFY, json=data), 422, "name_required")
        check_error(
            await client.post(VERIFY, json={**data, "name": "  "}), 422, "name_required"
        )
        check_error(
            await client.post(VERIFY, json={**data, "name": "я" * 101}),
            422,
            "invalid_input",
        )
        async with test_session_factory() as session:
            challenge = await session.get(OtpChallenge, data["challenge_id"])
            assert challenge.attempts == 0 and challenge.used_at is None
            assert challenge.code_hash != data["code"]
            assert await session.scalar(select(func.count()).select_from(User)) == 0

        response = await client.post(VERIFY, json={**data, "name": "  Анна  "})
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        result = response.json()
        account = result["account"]
        assert account == {
            "id": account["id"],
            "name": "Анна",
            "phone": "+70000000001",
            "account_type": "personal",
            "driver_profile_id": None,
            "driver_review_status": None,
        }
        tokens = result["tokens"]
        assert set(tokens) == {
            "access_token",
            "access_expires_at",
            "refresh_token",
            "refresh_expires_at",
        }
        assert tokens["access_expires_at"].endswith("Z") and tokens[
            "refresh_expires_at"
        ].endswith("Z")
        async with test_session_factory() as session:
            auth = await session.scalar(select(AuthSession))
            assert auth.refresh_token_hash != tokens["refresh_token"]
            assert datetime.fromisoformat(
                tokens["access_expires_at"]
            ) == auth.created_at + timedelta(minutes=15)
            assert datetime.fromisoformat(
                tokens["refresh_expires_at"]
            ) == auth.created_at + timedelta(days=7)
            assert (
                await session.scalar(
                    select(func.count()).select_from(IdempotencyRecord)
                )
                == 0
            )
        assert tokens["refresh_token"] not in caplog.text
        assert tokens["access_token"] not in caplog.text
        check_error(await client.post(VERIFY, json=data), 401, "otp_invalid")
        assert (
            await client.get(ME, headers=headers(tokens["access_token"]))
        ).json() == account

    async def test_attempts_committed_and_old_code_stays_spent(
        self, client, test_session_factory, monkeypatch
    ):
        clock = MOMENT

        async def db_time(session):
            return clock

        monkeypatch.setattr(service, "database_time", db_time)
        first = await request_login(client, test_session_factory, 1)
        clock = MOMENT + timedelta(seconds=59.999)
        limit = await client.post(REQUEST, json={"phone": "8(000)000-00-01"})
        check_error(limit, 429, "rate_limited")
        assert limit.headers["retry-after"] == "1"
        assert limit.json()["error"]["details"]["resend_at"] == "2026-01-01T00:01:00Z"
        clock = MOMENT + timedelta(seconds=60)
        second = await request_login(client, test_session_factory, 1)
        for _ in range(5):
            check_error(
                await client.post(VERIFY, json={**second, "code": "incorrect"}),
                401,
                "otp_invalid",
            )
        for data in (first, second):
            check_error(
                await client.post(VERIFY, json={**data, "name": "Анна"}),
                401,
                "otp_invalid",
            )
        async with test_session_factory() as session:
            assert (
                await session.scalars(
                    select(OtpChallenge.attempts).order_by(OtpChallenge.id)
                )
            ).all() == [0, 5]
            assert (
                await session.scalar(select(func.count()).select_from(AuthSession)) == 0
            )

    @pytest.mark.parametrize("elapsed, status", [(119.999, 200), (120, 401)])
    async def test_otp_expiry(
        self, client, test_session_factory, monkeypatch, elapsed, status
    ):
        clock = MOMENT

        async def db_time(session):
            return clock

        monkeypatch.setattr(service, "database_time", db_time)
        data = await request_login(client, test_session_factory, 1)
        clock += timedelta(seconds=elapsed)
        response = await client.post(VERIFY, json={**data, "name": "Анна"})
        assert response.status_code == status

    async def test_refresh_and_session_expiry(
        self, client, test_session_factory, monkeypatch
    ):
        result = await login(client, test_session_factory)
        tokens = result["tokens"]
        clock = datetime.fromisoformat(tokens["access_expires_at"])

        async def db_time(session):
            return clock

        monkeypatch.setattr(identity, "database_time", db_time)
        check_error(
            await client.get(ME, headers=headers(tokens["access_token"])),
            401,
            "session_invalid",
        )
        for _ in range(2):
            response = await client.post(
                REFRESH, json={"refresh_token": tokens["refresh_token"]}
            )
            assert response.status_code == 200
            current = response.json()
            assert current["refresh_token"] == tokens["refresh_token"]
            assert current["refresh_expires_at"] == tokens["refresh_expires_at"]
            assert current["access_token"] != tokens["access_token"]
            assert (
                await client.get(ME, headers=headers(current["access_token"]))
            ).status_code == 200
        clock = datetime.fromisoformat(tokens["refresh_expires_at"]) - timedelta(
            seconds=1
        )
        last = await client.post(
            REFRESH, json={"refresh_token": tokens["refresh_token"]}
        )
        assert last.json()["access_expires_at"] == tokens["refresh_expires_at"]
        clock += timedelta(seconds=1)
        check_error(
            await client.post(REFRESH, json={"refresh_token": tokens["refresh_token"]}),
            401,
            "session_invalid",
        )

    async def test_separate_sessions_and_deactivation(
        self, client, test_session_factory, monkeypatch
    ):
        clock = MOMENT

        async def db_time(session):
            return clock

        monkeypatch.setattr(service, "database_time", db_time)
        monkeypatch.setattr(identity, "database_time", db_time)
        original = await login(client, test_session_factory)
        sessions = [original["tokens"]]
        for _ in range(2):
            clock += timedelta(seconds=60)
            data = await request_login(client, test_session_factory, 1)
            response = await client.post(VERIFY, json={**data, "name": "Чужое имя"})
            assert response.json()["account"] == original["account"]
            sessions.append(response.json()["tokens"])
        first, second, third = [headers(item["access_token"]) for item in sessions]
        assert (await client.post(LOGOUT, headers=first)).status_code == 204
        check_error(await client.get(ME, headers=first), 401, "session_invalid")
        assert (await client.get(ME, headers=second)).status_code == 200
        assert (await client.get(ME, headers=third)).status_code == 200
        result = await client.post(DEACTIVATE, headers=second)
        assert result.status_code == 204 and result.content == b""
        check_error(
            await client.post(DEACTIVATE, headers=second), 401, "session_invalid"
        )
        for tokens in sessions:
            check_error(
                await client.get(ME, headers=headers(tokens["access_token"])),
                401,
                "session_invalid",
            )
            check_error(
                await client.post(
                    REFRESH, json={"refresh_token": tokens["refresh_token"]}
                ),
                401,
                "session_invalid",
            )
        clock += timedelta(seconds=60)
        check_error(
            await client.post(REQUEST, json={"phone": "+70000000001"}),
            403,
            "account_inactive",
        )
        async with test_session_factory() as session:
            assert await session.scalar(select(func.count()).select_from(User)) == 1
            assert not (await session.scalar(select(User))).is_active
            result = (await session.scalars(select(IdempotencyRecord))).one()
            assert result.response_body is None and result.response_status == 204
            assert result.request_key == UUID(second["Idempotency-Key"])

    async def test_dispatcher_purpose_and_logout(self, client, test_session_factory):
        async with test_session_factory() as session:
            async with session.begin():
                user = await add_user(session, 2, dispatcher=True)
            data = OtpRequest(phone=user.phone)
            check_error(
                await client.post(REQUEST, json=data.model_dump()),
                403,
                "role_forbidden",
            )
            with pytest.raises(ServiceError, match="role_forbidden"):
                await service.request_otp(
                    session, OtpRequest(phone="+70000000001"), OtpPurpose.DISPATCHER
                )
            issued = await service.request_otp(session, data, OtpPurpose.DISPATCHER)
            code = await service.console_code(session, issued.challenge_id)
            verification = OtpVerification(challenge_id=issued.challenge_id, code=code)
            check_error(
                await client.post(VERIFY, json=verification.model_dump()),
                401,
                "otp_invalid",
            )
            login_result = await service.verify_otp(
                session, verification, OtpPurpose.DISPATCHER
            )
            assert isinstance(login_result, DispatcherLogin)
            async with session.begin():
                ref = await session_by_token(
                    session, login_result.token, OtpPurpose.DISPATCHER
                )
                actor = await load_actor(
                    session, ref, account_type=AccountType.DISPATCHER
                )
                assert actor.auth.expires_at == actor.auth.created_at + timedelta(
                    hours=8
                )
            check_error(
                await client.post(REFRESH, json={"refresh_token": login_result.token}),
                401,
                "session_invalid",
            )
            check_error(
                await client.get(ME, headers=headers(login_result.token)),
                401,
                "session_invalid",
            )
            await service.dispatcher_logout(session, login_result.token)
            with pytest.raises(ServiceError, match="session_invalid"):
                await service.dispatcher_logout(session, login_result.token)

    async def test_bad_inputs_do_not_leak_data_or_grant_rights(
        self, client, test_session_factory
    ):
        data = await request_login(client, test_session_factory, 1)
        for field in ("account_type", "role", "user_id", "actor_id"):
            response = await client.post(VERIFY, json={**data, field: "dispatcher"})
            check_error(response, 422, "invalid_input")
            assert data["code"] not in response.text
        check_error(await client.get(ME), 401, "session_invalid")
        check_error(
            await client.get(ME, headers=headers("bad")), 401, "session_invalid"
        )
        check_error(
            await client.post(REFRESH, json={"refresh_token": "bad"}),
            401,
            "session_invalid",
        )
        check_error(
            await client.post(VERIFY, json={**data, "challenge_id": True}),
            422,
            "invalid_input",
        )
        issued = await client.post(VERIFY, json={**data, "name": "Иван"})
        token = issued.json()["tokens"]["access_token"]
        check_error(
            await client.get(ME, headers=headers(token + "x")), 401, "session_invalid"
        )
        access = {"Authorization": f"Bearer {token}"}
        check_error(
            await client.get(ME + "?user_id=2", headers=access), 422, "invalid_input"
        )
        check_error(await client.post(DEACTIVATE, headers=access), 422, "invalid_input")
        check_error(
            await client.post(
                DEACTIVATE, headers=headers(token), json={"role": "dispatcher"}
            ),
            422,
            "invalid_input",
        )
        assert (await client.get(ME, headers=access)).status_code == 200

    async def test_openapi(self, client):
        schema = (await client.get("/openapi.json")).json()
        assert "HTTPValidationError" not in json.dumps(schema["paths"][ME])
        assert schema["paths"][ME]["get"]["security"] == [{"HTTPBearer": []}]
        operation = schema["paths"][DEACTIVATE]["post"]
        assert operation["parameters"][0]["name"] == "Idempotency-Key"
        assert operation["parameters"][0]["required"]
        assert "content" not in operation["responses"]["204"]

    async def test_duplicate_headers_and_private_errors(
        self, client, test_session_factory, monkeypatch
    ):
        from httpx import ASGITransport, AsyncClient

        from app.main import app

        result = await login(client, test_session_factory)
        token = result["tokens"]["access_token"]
        access = list(headers(token).items())
        check_error(
            await client.get(ME, headers=[access[0], access[0]]), 401, "session_invalid"
        )
        check_error(
            await client.post(DEACTIVATE, headers=[*access, access[1]]),
            422,
            "invalid_input",
        )
        check_error(
            await client.post(
                VERIFY, json={"challenge_id": 2147483647, "code": "wrong"}
            ),
            401,
            "otp_invalid",
        )
        assert (await client.get(ME, headers=access)).status_code == 200

        async def broken(*args):
            raise RuntimeError("PRIVATE_DIAGNOSTIC")

        monkeypatch.setattr(service, "current_account", broken)
        transport = ASGITransport(app=app, raise_app_exceptions=False)
        async with AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as test_client:
            response = await test_client.get(ME, headers=access)
        check_error(response, 500, "internal_error")
        assert "PRIVATE_DIAGNOSTIC" not in response.text and token not in response.text
        assert response.headers["cache-control"] == "no-store"

    async def test_real_wrong_code_and_secret_change(
        self, client, test_session_factory, monkeypatch
    ):
        from secrets import token_urlsafe

        from pydantic import SecretStr

        data = await request_login(client, test_session_factory, 1)
        wrong = "000000" if data["code"] != "000000" else "111111"
        check_error(
            await client.post(VERIFY, json={**data, "code": wrong}), 401, "otp_invalid"
        )
        monkeypatch.setattr(settings, "auth_secret", SecretStr(token_urlsafe(32)))
        async with test_session_factory() as session:
            with pytest.raises(ServiceError, match="otp_invalid"):
                await service.console_code(session, data["challenge_id"])
            assert (await session.get(OtpChallenge, data["challenge_id"])).attempts == 1
        check_error(
            await client.post(VERIFY, json={**data, "name": "Анна"}), 401, "otp_invalid"
        )
