from typing import Annotated
from uuid import UUID

from fastapi import Depends, Header, Path, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictInt
from sqlalchemy.exc import DBAPIError
from starlette.exceptions import HTTPException

from app.core.errors import ServiceError


class CommandInput(BaseModel):
    model_config = ConfigDict(
        extra="forbid", allow_inf_nan=False, hide_input_in_errors=True
    )


MAX_ID = 2_147_483_647
type PathID = Annotated[int, Path(gt=0, le=MAX_ID)]
type PositiveID = Annotated[StrictInt, Field(gt=0, le=MAX_ID)]


class ErrorDetails(BaseModel):
    code: str
    message: str
    retryable: bool
    details: dict | None = None


class ErrorResponse(BaseModel):
    error: ErrorDetails


ERROR_RESPONSES = {
    status: {"model": ErrorResponse}
    for status in (401, 403, 404, 409, 422, 429, 500, 503)
}


async def request_key(
    request: Request,
    key: Annotated[UUID, Header(alias="Idempotency-Key")],
) -> UUID:
    if len(request.headers.getlist("idempotency-key")) != 1:
        raise ServiceError("invalid_input")
    return key


type RequestKey = Annotated[UUID, Depends(request_key)]


async def no_query(request: Request) -> None:
    if request.query_params:
        raise ServiceError("invalid_input")


async def no_body(request: Request) -> None:
    if await request.body():
        raise ServiceError("invalid_input")


def error_response(error: ServiceError) -> JSONResponse:
    headers = {"Cache-Control": "no-store"}
    if error.retry_after is not None:
        headers["Retry-After"] = str(error.retry_after)
    body = ErrorResponse(
        error=ErrorDetails(
            code=error.code,
            message=error.message,
            retryable=error.status in (429, 500, 503),
            details=error.details,
        )
    )
    return JSONResponse(
        body.model_dump(mode="json", exclude_none=True),
        status_code=error.status,
        headers=headers,
    )


async def handle_error(request: Request, exc: Exception) -> JSONResponse:
    if isinstance(exc, ServiceError):
        return error_response(exc)
    if isinstance(exc, RequestValidationError):
        return error_response(ServiceError("invalid_input"))
    if isinstance(exc, DBAPIError) and getattr(exc.orig, "sqlstate", None) in {
        "40001",
        "40P01",
    }:
        return error_response(ServiceError("temporarily_unavailable"))
    if isinstance(exc, HTTPException):
        if exc.status_code == 404:
            return error_response(ServiceError("not_found"))
        response = error_response(ServiceError("invalid_input"))
        response.status_code = exc.status_code
        if exc.headers:
            response.headers.update(exc.headers)
        return response
    return error_response(ServiceError("internal_error"))
