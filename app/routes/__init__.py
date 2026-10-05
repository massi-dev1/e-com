"""Version-one router composition belongs here as routes are implemented."""

from fastapi import APIRouter

from app.routes.admin import router as admin_router
from app.routes.auth import router as auth_router
from app.routes.catalog import router as catalog_router
from app.routes.customer import router as customer_router
from app.routes.store import router as store_router

api_router = APIRouter(prefix="/api/v1")

api_router.include_router(auth_router)
api_router.include_router(store_router)
api_router.include_router(customer_router)
api_router.include_router(catalog_router)
api_router.include_router(admin_router)
