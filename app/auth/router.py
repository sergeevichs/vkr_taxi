from fastapi import APIRouter, Depends, Response

from app.api.common import RequestKey, no_body, no_query
from app.auth import service
from app.auth.dependencies import MobileAccess
from app.auth.models import OtpPurpose
from app.auth.schemas import (
    Account,
    LoginResult,
    OtpIssued,
    OtpRequest,
    OtpVerification,
    RefreshRequest,
    Tokens,
)
from app.db.session import SessionDep

router = APIRouter(tags=["Вход и профиль"], dependencies=[Depends(no_query)])


@router.post("/auth/otp/request")
async def request_otp(data: OtpRequest, session: SessionDep) -> OtpIssued:
    return await service.request_otp(session, data, OtpPurpose.MOBILE)


@router.post("/auth/otp/verify")
async def verify_otp(
    data: OtpVerification, session: SessionDep, response: Response
) -> LoginResult:
    response.headers["Cache-Control"] = "no-store"
    result = await service.verify_otp(session, data, OtpPurpose.MOBILE)
    assert isinstance(result, LoginResult)
    return result


@router.post("/auth/refresh")
async def refresh(
    data: RefreshRequest, session: SessionDep, response: Response
) -> Tokens:
    response.headers["Cache-Control"] = "no-store"
    return await service.refresh(session, data.refresh_token)


@router.post("/auth/logout", status_code=204, dependencies=[Depends(no_body)])
async def logout(access: MobileAccess, session: SessionDep) -> None:
    await service.logout(session, access)


@router.get("/me", dependencies=[Depends(no_body)])
async def me(access: MobileAccess, session: SessionDep) -> Account:
    return await service.current_account(session, access)


@router.post("/me/deactivate", status_code=204, dependencies=[Depends(no_body)])
async def deactivate(
    access: MobileAccess, key: RequestKey, session: SessionDep
) -> None:
    await service.deactivate(session, access, key)
