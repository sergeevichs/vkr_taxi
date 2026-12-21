from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from app.api.common import no_body
from app.auth.dependencies import MobileAccess
from app.auth.identity import load_actor
from app.core.errors import ServiceError
from app.db.session import SessionDep
from app.geo.catalog import Catalog, get_catalog
from app.geo.schemas import SearchResult

router = APIRouter(tags=["Адреса"])


@router.get("/places", dependencies=[Depends(no_body)])
async def places(
    q: Annotated[str, Query(min_length=1)],
    request: Request,
    access: MobileAccess,
    session: SessionDep,
    catalog: Annotated[Catalog, Depends(get_catalog)],
) -> SearchResult:
    if len(request.query_params.multi_items()) != 1:
        raise ServiceError("invalid_input")
    async with session.begin():
        actor = await load_actor(session, access, lock=False)
        await actor.checked_time(session)
    return SearchResult(catalog_version=catalog.version, items=catalog.search(q))
