from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException

from app.api.common import handle_error
from app.api.router import api_router
from app.core.config import settings
from app.core.errors import ServiceError
from app.db.session import engine, session_factory
from app.dispatcher.pages import page
from app.dispatcher.router import router as dispatcher_router
from app.geo.osrm import open_router
from app.notifications.listener import listening


# выполнение кода при запуске и завершении приложения
@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    try:
        async with open_router() as router, listening(session_factory) as hub:
            app.state.hub = hub
            app.state.osrm = router
            yield
    finally:
        # закрываем все соединения из пула и заменяем сам пул на новый и пустой
        await engine.dispose()


async def service_error(request: Request, exc: ServiceError) -> Response:
    if request.url.path.startswith("/dispatcher/"):
        return page(
            request,
            "login"
            if exc.code in ("session_invalid", "otp_invalid", "rate_limited")
            or request.url.path.startswith("/dispatcher/login")
            else "error",
            error=exc,
        )
    return await handle_error(request, exc)


app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    lifespan=lifespan,
    exception_handlers={
        ServiceError: service_error,
        RequestValidationError: handle_error,
        HTTPException: handle_error,
        Exception: handle_error,
    },
)  # создаем ASGI-приложение

# подключаем центральный маршрутизатор со всеми эндпоинтами
app.include_router(api_router)
app.include_router(dispatcher_router)
