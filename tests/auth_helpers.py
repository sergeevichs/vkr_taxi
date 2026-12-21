from uuid import uuid4

from httpx import AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth.models import OtpPurpose
from app.auth.schemas import OtpRequest, OtpVerification
from app.auth.service import DispatcherLogin, console_code, request_otp, verify_otp
from tests.factories import add_user

API = "/api/v1"


def check_error(response: Response, status: int, code: str) -> None:
    assert response.status_code == status
    data = response.json()
    assert set(data) == {"error"}
    assert data["error"]["code"] == code
    assert data["error"]["message"]
    assert isinstance(data["error"]["retryable"], bool)


def headers(token: str, *, key: str | None = None) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "Idempotency-Key": key or str(uuid4())}


async def request_login(
    client: AsyncClient, factory: async_sessionmaker[AsyncSession], number: int
) -> dict:
    response = await client.post(
        f"{API}/auth/otp/request", json={"phone": f"+7{number:010d}"}
    )
    assert response.status_code == 200
    issued = response.json()
    assert set(issued) == {"challenge_id", "expires_at", "resend_at", "server_time"}
    async with factory() as session:
        code = await console_code(session, issued["challenge_id"])
    return {"challenge_id": issued["challenge_id"], "code": code}


async def login(
    client: AsyncClient, factory: async_sessionmaker[AsyncSession], number: int = 1
) -> dict:
    data = await request_login(client, factory, number)
    response = await client.post(
        f"{API}/auth/otp/verify", json={**data, "name": f"Имя {number}"}
    )
    assert response.status_code == 200
    return response.json()


async def dispatcher_login(
    factory: async_sessionmaker[AsyncSession], number: int = 10
) -> str:
    async with factory() as session:
        async with session.begin():
            user = await add_user(session, number, dispatcher=True)
        issued = await request_otp(
            session, OtpRequest(phone=user.phone), OtpPurpose.DISPATCHER
        )
        code = await console_code(session, issued.challenge_id)
        result = await verify_otp(
            session,
            OtpVerification(challenge_id=issued.challenge_id, code=code),
            OtpPurpose.DISPATCHER,
        )
    assert isinstance(result, DispatcherLogin)
    return result.token
