"""Version-one router composition belongs here as routes are implemented."""

from fastapi import APIRouter

from app.routes.admin import router as admin_router
from app.routes.auth import router as auth_router
from app.routes.cart_checkout import router as cart_checkout_router
from app.routes.catalog import router as catalog_router
from app.routes.customer import router as customer_router
from app.routes.engagement_reporting import router as engagement_reporting_router
from app.routes.orders import router as orders_router
from app.routes.returns_finance import router as returns_finance_router
from app.routes.shipping import router as shipping_router
from app.routes.staff import router as staff_router
from app.routes.store import router as store_router

api_router = APIRouter(prefix="/api/v1")

api_router.include_router(auth_router)
api_router.include_router(store_router)
api_router.include_router(customer_router)
api_router.include_router(catalog_router)
api_router.include_router(admin_router)
api_router.include_router(staff_router)
api_router.include_router(cart_checkout_router)
api_router.include_router(shipping_router)
api_router.include_router(orders_router)
api_router.include_router(returns_finance_router)
api_router.include_router(engagement_reporting_router)
