"""Служебные формы Д01–Д11. Возврат только по локальным маршрутам и известным фильтрам."""

from fastapi import APIRouter, Request, Response
from fastapi.responses import FileResponse, RedirectResponse

from app.auth.models import OtpPurpose
from app.auth.schemas import OtpRequest, OtpVerification
from app.auth.service import DispatcherLogin, dispatcher_logout, request_otp, verify_otp
from app.core.errors import ServiceError
from app.core.policy import DISPATCHER_SESSION_TTL
from app.db.session import SessionDep
from app.dispatcher.forms import (
    LOGIN,
    SESSION,
    command_key,
    filters,
    form,
    number,
    parse,
    session_token,
    set_cookie,
)
from app.dispatcher.orders import OrderQuery, list_orders, order_details
from app.dispatcher.pages import ROOT, page
from app.dispatcher.resolution import Resolution, resolve_order
from app.dispatcher.reviews import (
    ReviewDecision,
    ReviewQuery,
    Serviceability,
    apply_decision,
    list_reviews,
)

router = APIRouter(prefix="/dispatcher", include_in_schema=False)


def redirect(location: str) -> Response:
    return RedirectResponse(
        location, status_code=303, headers={"Cache-Control": "no-store"}
    )


@router.get("/style.css")
async def stylesheet():
    return FileResponse(ROOT / "style.css", media_type="text/css")


@router.get("/login")
async def login(request: Request):
    return page(request, "login")


@router.post("/login/request")
async def issue(request: Request, session: SessionDep):
    data = parse(OtpRequest, await form(request, login=True))
    issued = await request_otp(session, data, OtpPurpose.DISPATCHER)
    return page(request, "login", challenge_id=issued.challenge_id, issued=issued)


@router.post("/login/verify")
async def verify(request: Request, session: SessionDep):
    fields = await form(request, login=True)
    if set(fields) != {"challenge_id", "code"}:
        raise ServiceError("invalid_input")
    data = parse(OtpVerification, fields)
    try:
        result = await verify_otp(session, data, OtpPurpose.DISPATCHER)
    except ServiceError as exc:
        if exc.code != "otp_invalid":
            raise
        return page(request, "login", challenge_id=data.challenge_id, error=exc)
    assert isinstance(result, DispatcherLogin)
    response = redirect("/dispatcher/orders")
    set_cookie(response, LOGIN, "", age=0)
    set_cookie(
        response, SESSION, result.token, age=int(DISPATCHER_SESSION_TTL.total_seconds())
    )
    return response


@router.post("/logout", name="dispatcher_logout")
async def logout(request: Request, session: SessionDep):
    if await form(request):
        raise ServiceError("invalid_input")
    await dispatcher_logout(session, session_token(request))
    response = redirect("/dispatcher/login")
    set_cookie(response, SESSION, "", age=0)
    return response


@router.get("/reviews")
async def reviews(request: Request, session: SessionDep):
    query = filters(request, ReviewQuery)
    return await review_list(request, session, query)


async def review_list(request, session, query, **context):
    results = await list_reviews(session, session_token(request), query)
    following = (
        query.model_copy(update={"cursor": results.next_cursor}).location()
        if results.next_cursor
        else None
    )
    return page(
        request,
        "reviews",
        query=query,
        rows=results.items,
        now=results.now,
        following=following,
        **context,
    )


@router.post("/drivers/{driver_id}/review")
async def review_driver(request: Request, session: SessionDep, driver_id: str):
    return await review(request, session, "driver", number(driver_id), ReviewDecision)


@router.post("/vehicles/{vehicle_id}/review")
async def review_car(request: Request, session: SessionDep, vehicle_id: str):
    return await review(request, session, "vehicle", number(vehicle_id), ReviewDecision)


@router.post("/vehicles/{vehicle_id}/serviceability")
async def inspect_car(request: Request, session: SessionDep, vehicle_id: str):
    return await review(request, session, "vehicle", number(vehicle_id), Serviceability)


async def review(request, session, kind, target, model):
    fields = await form(request)
    query = filters(request, ReviewQuery)
    if "kind" in request.query_params and kind != query.kind:
        raise ServiceError("invalid_input")
    query.kind = kind
    try:
        key = command_key(fields)
        result = await apply_decision(
            session, session_token(request), key, query, target, parse(model, fields)
        )
    except ServiceError as exc:
        if exc.status not in (409, 422):
            raise
        return await review_list(
            request,
            session,
            query,
            error=exc,
            failed_id=target,
            reason=fields.get("reason", "") if exc.status == 422 else "",
        )
    return redirect(result.location)


@router.get("/orders")
async def orders(request: Request, session: SessionDep):
    query = filters(request, OrderQuery)
    context = await list_orders(session, session_token(request), query)
    return page(request, "orders", query=query, **context)


@router.get("/orders/{order_id}")
async def card(request: Request, session: SessionDep, order_id: str):
    return await details(request, session, number(order_id))


async def details(request, session, oid, **context):
    query = filters(request, OrderQuery)
    data = await order_details(session, session_token(request), oid)
    return page(request, "order", query=query, **data, **context)


@router.post("/orders/{order_id}/resolve")
async def resolve(request: Request, session: SessionDep, order_id: str):
    fields = await form(request)
    oid = number(order_id)
    query = filters(request, OrderQuery)
    try:
        key = command_key(fields)
        await resolve_order(
            session, session_token(request), key, oid, parse(Resolution, fields)
        )
    except ServiceError as exc:
        if exc.status not in (409, 422):
            raise
        return await details(
            request,
            session,
            oid,
            error=exc,
            reason=fields.get("reason", "") if exc.status == 422 else "",
        )
    return redirect(query.location(oid))
