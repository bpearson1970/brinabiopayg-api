# utils/portal_deps.py
from datetime import datetime, timezone
from fastapi import Request, HTTPException, status
from fastapi.responses import RedirectResponse
from services.odoo_client import odoo
from services.odoo_helpers import get_odoo_param

PORTAL_COOKIE_NAME = get_odoo_param("payg.portal_cookie_name", default="payg_portal_session")
PORTAL_USER_MODEL = get_odoo_param("payg.portal_user_model", default="x_payg_portal_users")

async def get_current_portal_user(request: Request, auto_redirect: bool = False):
    """
    Validates the portal cookie against Odoo.
    Returns the user dict if valid, or raises HTTPException / Redirects.
    """
    token = request.cookies.get(PORTAL_COOKIE_NAME)
    if not token:
        if auto_redirect:
            raise HTTPException(status_code=status.HTTP_303_SEE_OTHER, headers={"Location": "/portal/auth/login"})
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")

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
        if auto_redirect:
            raise HTTPException(status_code=status.HTTP_303_SEE_OTHER, headers={"Location": "/portal/auth/login"})
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid session")

    user = users[0]

    # Validate token expiry
    if user.get("x_invite_expires_at"):
        try:
            expiry = datetime.strptime(
                user["x_invite_expires_at"], "%Y-%m-%d %H:%M:%S"
            ).replace(tzinfo=timezone.utc)
            if datetime.now(timezone.utc) > expiry:
                if auto_redirect:
                    raise HTTPException(status_code=status.HTTP_303_SEE_OTHER, headers={"Location": "/portal/auth/login"})
                raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session expired")
        except HTTPException:
            raise
        except Exception:
            pass

    return user

async def get_portal_admin_user(request: Request):
    """Guards endpoints that require administrator privileges."""
    user = await get_current_portal_user(request, auto_redirect=False)
    if user.get("x_user_type") != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin privileges required")
    return user
