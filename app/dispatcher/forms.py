"""Обработка обычных HTML-форм. Секреты остаются в защищённых cookie."""

import hmac
from secrets import token_urlsafe
from uuid import UUID

from fastapi import Request, Response
from pydantic import BaseModel, ValidationError
from starlette.datastructures import ImmutableMultiDict

from app.api.common import MAX_ID
from app.core.errors import ServiceError

LOGIN = "__Host-kasimov-login"
SESSION = "__Host-kasimov-dispatcher"


def set_cookie(response: Response, name: str, value: str, *, age: int) -> None:
    response.set_cookie(
        name, value, max_age=age, httponly=True, secure=True, samesite="lax"
    )


def login_id(request: Request) -> str:
    return request.cookies.get(LOGIN) or token_urlsafe(32)


def session_token(request: Request) -> str:
    if token := request.cookies.get(SESSION):
        return token
    raise ServiceError("session_invalid")


def csrf_token(token: str) -> str:
    return hmac.digest(token.encode(), b"kasimov:dispatcher:form", "sha256").hex()


def single(data: ImmutableMultiDict) -> dict[str, str]:
    items = data.multi_items()
    if len(items) != len(data) or any(not isinstance(value, str) for _, value in items):
        raise ServiceError("invalid_input")
    return dict(items)


async def form(request: Request, *, login: bool = False) -> dict[str, str]:
    token = request.cookies.get(LOGIN) if login else session_token(request)
    if (
        request.headers.get("content-type", "").split(";")[0].strip().lower()
        != "application/x-www-form-urlencoded"
    ):
        raise ServiceError("invalid_input")
    async with request.form() as fields:
        data = single(fields)
    supplied = data.pop("csrf_token", "")
    if (
        not token
        or not supplied.isascii()
        or not hmac.compare_digest(supplied, csrf_token(token))
    ):
        raise ServiceError("form_invalid")
    return data


def command_key(data: dict) -> UUID:
    try:
        return UUID(data.pop("request_key"))
    except (ValueError, KeyError):
        raise ServiceError("invalid_input") from None


def number(value: str) -> int:
    if not (
        value.isascii()
        and value.isdigit()
        and len(value) <= 10
        and 0 < int(value) <= MAX_ID
    ):
        raise ServiceError("invalid_input")
    return int(value)


def parse[T: BaseModel](model: type[T], data: dict[str, str]) -> T:
    converted = {}
    for key, value in data.items():
        if (
            key
            in {"assignment_id", "expected_next_assignment_id", "expected_last_seen_at"}
            and not value
        ):
            converted[key] = None
        elif key in {
            "challenge_id",
            "submission_no",
            "expected_version",
            "assignment_id",
            "expected_next_assignment_id",
            "expected_service_version",
            "order_id",
        }:
            converted[key] = number(value)
        elif key in {"is_serviceable", "needs_review"}:
            if value not in ("true", "false"):
                raise ServiceError("invalid_input")
            converted[key] = value == "true"
        else:
            converted[key] = value
    try:
        return model.model_validate(converted)
    except ValidationError:
        raise ServiceError("invalid_input") from None


def filters[T: BaseModel](request: Request, model: type[T]) -> T:
    fields = single(request.query_params)
    return parse(
        model,
        {
            k: v
            for k, v in fields.items()
            if v or k not in ("status", "order_id", "needs_review")
        },
    )
