from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from app.api.common import PathID, RequestKey, no_body, no_query
from app.auth.dependencies import MobileAccess
from app.core.errors import ServiceError
from app.db.session import SessionDep
from app.geo.catalog import Catalog, get_catalog
from app.geo.osrm import Osrm
from app.orders import passenger, registration
from app.orders.schemas import (
    ActiveOrder,
    History,
    OrderInput,
    PassengerOrder,
    Quote,
    QuoteInput,
    Receipt,
)

router = APIRouter(tags=["Поездки пассажира"])


async def get_router(request: Request) -> Osrm:
    return request.app.state.osrm


type RouterDep = Annotated[Osrm, Depends(get_router)]


@router.post("/quotes", status_code=201, dependencies=[Depends(no_query)])
async def quote(
    data: QuoteInput,
    access: MobileAccess,
    session: SessionDep,
    roads: RouterDep,
    catalog: Annotated[Catalog, Depends(get_catalog)],
) -> Quote:
    return await registration.create_quote(session, access, data, catalog, roads)


@router.post("/orders", status_code=201, dependencies=[Depends(no_query)])
async def register(
    data: OrderInput,
    access: MobileAccess,
    key: RequestKey,
    session: SessionDep,
    roads: RouterDep,
) -> Receipt:
    return await registration.register_order(session, access, key, data.quote_id, roads)


@router.get("/orders/active", dependencies=[Depends(no_query), Depends(no_body)])
async def active(access: MobileAccess, session: SessionDep) -> ActiveOrder:
    return await passenger.active_order(session, access)


@router.get("/orders/{order_id}", dependencies=[Depends(no_query), Depends(no_body)])
async def details(
    order_id: PathID, access: MobileAccess, session: SessionDep
) -> PassengerOrder:
    return await passenger.details(session, access, order_id)


@router.get("/orders", dependencies=[Depends(no_body)])
async def history(
    request: Request,
    access: MobileAccess,
    session: SessionDep,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
) -> History:
    params = request.query_params
    if params.keys() - {"cursor", "limit"} or len(params.multi_items()) != len(params):
        raise ServiceError("invalid_input")
    return await passenger.history(session, access, cursor, limit)


@router.post(
    "/orders/{order_id}/cancel", dependencies=[Depends(no_query), Depends(no_body)]
)
async def cancel(
    order_id: PathID, access: MobileAccess, key: RequestKey, session: SessionDep
) -> Receipt:
    return await passenger.cancel(session, access, key, order_id)
