# utils/portal_deps.py

from datetime import datetime, timezone
from fastapi import Request, HTTPException, status
from services.odoo_client import odoo
from services.odoo_helpers import get_odoo_param

# Centralized Portal Configuration Parameters from Odoo
PORTAL_TOKEN_EXPIRY_HOURS = int(get_odoo_param("payg.portal_token_expiry_hours", default=12))
PORTAL_SESSION_TIMEOUT_MINUTES = int(get_odoo_param("payg.portal_session_timeout_minutes", default=30))
PORTAL_TIMEOUT_SECONDS = PORTAL_SESSION_TIMEOUT_MINUTES * 60
PORTAL_TOTP_ISSUER = get_odoo_param("payg.portal_totp_issuer", default="not set")
PORTAL_COOKIE_NAME = get_odoo_param("payg.portal_cookie_name", default="payg_portal_session")
VERSION_MODEL = get_odoo_param("payg.version_model", default="x_payg_version")
PORTAL_USER_MODEL = get_odoo_param("payg.portal_user_model", default="x_payg_portal_users")
PORTAL_PAGE_TITLE = get_odoo_param("payg.portal_page_title", default="BrinaBio PAYG Portal (Default)")

def get_user_by_token(token: str):
    """Fetches and verifies active portal user from Odoo by session token."""
    if not token:
        return None

    users = odoo.execute_kw(
        PORTAL_USER_MODEL,
        "search_read",
        [[("x_invite_token", "=", token), ("x_active", "=", True)]],
        {
            "fields": [
                "id",
                "x_name",
                "x_email_address",
                "x_user_type",
                "x_last_login",
                "x_invite_expires_at",
                "x_totp_enabled",
            ],
            "limit": 1,
        },
    )

    if not users:
        return None

    user = users[0]

    # Check token expiry
    if user.get("x_invite_expires_at"):
        try:
            expiry = datetime.strptime(
                user["x_invite_expires_at"], "%Y-%m-%d %H:%M:%S"
            ).replace(tzinfo=timezone.utc)
            if datetime.now(timezone.utc) > expiry:
                return None
        except Exception:
            pass

    return user


async def get_current_portal_user(request: Request) -> dict:
    """Dependency for JSON APIs: returns active user or 401."""
    token = request.cookies.get(PORTAL_COOKIE_NAME)
    user = get_user_by_token(token)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session expired or unauthorized"
        )
    return user


async def require_portal_admin(request: Request) -> dict:
    """Dependency that ensures the current user has admin rights."""
    user = await get_current_portal_user(request)
    if user.get("x_user_type") != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin privileges required"
        )
    return user
