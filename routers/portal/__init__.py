# routers/portal/__init__.py

from fastapi import APIRouter

# Import routers from the portal package
from routers.portal.portal_dashboard import router as dashboard_router
from routers.portal.portal_my_details import router as my_details_router
from routers.portal.portal_auth import router as auth_router
from routers.portal.portal_config import router as config_router
from routers.portal.portal_users import router as users_router

# Create the single umbrella portal router
portal_router = APIRouter()

# Register each sub-router onto the umbrella
portal_router.include_router(dashboard_router)
portal_router.include_router(my_details_router)
portal_router.include_router(auth_router)
portal_router.include_router(config_router)
portal_router.include_router(users_router)

__all__ = ["portal_router"]
