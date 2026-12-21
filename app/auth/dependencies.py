from typing import Annotated

from fastapi import Depends, Request, WebSocket
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.requests import HTTPConnection

from app.auth.tokens import SessionRef, read_access
from app.core.errors import ServiceError

_bearer = HTTPBearer(auto_error=False)


async def mobile_access(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> SessionRef:
    return _access(request, credentials)


async def socket_access(websocket: WebSocket) -> SessionRef:
    return _access(websocket, await _bearer(websocket))


def _access(
    request: HTTPConnection, credentials: HTTPAuthorizationCredentials | None
) -> SessionRef:
    if credentials is None or len(request.headers.getlist("authorization")) != 1:
        raise ServiceError("session_invalid")
    return read_access(credentials.credentials)


type MobileAccess = Annotated[SessionRef, Depends(mobile_access)]
