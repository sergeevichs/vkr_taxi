from fastapi import APIRouter

from app.api.common import ERROR_RESPONSES
from app.auth.router import router as auth_router
from app.drivers.router import router as drivers_router
from app.geo.router import router as geo_router
from app.notifications.router import router as notifications_router
from app.orders.router import router as orders_router

api_router = APIRouter(prefix="/api/v1", responses=ERROR_RESPONSES)
api_router.include_router(auth_router)
api_router.include_router(drivers_router)
api_router.include_router(geo_router)
api_router.include_router(orders_router)
api_router.include_router(notifications_router)
