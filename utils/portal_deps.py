# utils/portal_deps.py

from datetime import datetime, timezone, timedelta
from fastapi import Request, HTTPException, status
from fastapi.responses import HTMLResponse, RedirectResponse
from services.odoo_client import odoo
from services.odoo_helpers import get_odoo_param
from utils.doc_helpers import get_html_branding_context

# Centralized Portal Configuration Parameters from Odoo
PORTAL_TOKEN_EXPIRY_HOURS = int(get_odoo_param("payg.portal_token_expiry_hours", default=12))
PORTAL_SESSION_TIMEOUT_MINUTES = int(get_odoo_param("payg.portal_session_timeout_minutes", default=30))
PORTAL_TIMEOUT_SECONDS = PORTAL_SESSION_TIMEOUT_MINUTES * 60
PORTAL_TOTP_ISSUER = get_odoo_param("payg.portal_totp_issuer", default="not set")
PORTAL_COOKIE_NAME = get_odoo_param("payg.portal_cookie_name", default="payg_portal_session")
VERSION_MODEL = get_odoo_param("payg.version_model", default="x_payg_version")
PORTAL_USER_MODEL = get_odoo_param("payg.portal_user_model", default="x_payg_portal_users")
PORTAL_PAGE_TITLE = get_odoo_param("payg.portal_page_title", default="BrinaBio PAYG Portal (Default)")

def get_portal_base_context(request: Request, user: dict, odoo) -> dict:
    """
    Builds the common context dictionary required by templates/portal/base.html
    for all authenticated portal pages, and extends the user's session in Odoo.
    """
    # 1. Fetch latest version from x_payg_version
    app_version = "Version 1.0.0"
    version_date = "December 2026"
    try:
        versions = odoo.execute_kw(
            VERSION_MODEL,
            "search_read",
            [[]],
            {
                "fields": ["x_name", "x_release_date"],
                "order": "create_date desc",
                "limit": 1,
            },
        )
        if versions:
            latest = versions[0]
            if latest.get("x_name"):
                app_version = latest["x_name"]
            if latest.get("x_release_date"):
                try:
                    rel_dt = datetime.strptime(str(latest["x_release_date"]), "%Y-%m-%d")
                    version_date = f"{rel_dt.day} {rel_dt.strftime('%B %Y')}"
                except Exception:
                    version_date = str(latest["x_release_date"])
    except Exception as e:
        print(f"[PORTAL DEPS] Could not fetch version from {VERSION_MODEL}: {e}", flush=True)

    # 2. Format ISO string for client-side local time rendering
    last_login_iso = ""
    if user.get("x_last_login"):
        try:
            dt = datetime.strptime(user["x_last_login"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
            last_login_iso = dt.isoformat()
        except Exception:
            last_login_iso = user["x_last_login"]

    # 3. Extend session in Odoo
    # NEED TO REPEAT IF PARAMETER CHANGED IN BY ADMINISTRATOR
    PORTAL_SESSION_TIMEOUT_MINUTES = int(get_odoo_param("payg.portal_session_timeout_minutes", default=30))
    
    new_expiry = datetime.now(timezone.utc) + timedelta(minutes=PORTAL_SESSION_TIMEOUT_MINUTES)
    try:
        odoo.execute_kw(
            PORTAL_USER_MODEL,
            "write",
            [[user["id"]], {"x_invite_expires_at": new_expiry.strftime("%Y-%m-%d %H:%M:%S")}],
        )
    except Exception as e:
        print(f"[PORTAL DEPS] Warning updating session expiry: {e}", flush=True)

    branding = get_html_branding_context()

    return {
        "request": request,
        "page_title": PORTAL_PAGE_TITLE,
        "user_name": user.get("x_name", "Portal User"),
        "user": user,
        "user_type": user.get("x_user_type"),
        "is_admin": user.get("x_is_admin", user.get("is_admin", False)),
        "last_login_iso": last_login_iso,
        "app_version": app_version,
        "version_date": version_date,
        "timeout_minutes": PORTAL_SESSION_TIMEOUT_MINUTES,
        **branding,
    }

def build_portal_response(html_content: str, token: str) -> HTMLResponse:
    """
    Returns an HTMLResponse with secure, no-cache headers and refreshes the session cookie.
    """

    # NEED TO REPEAT IF PARAMETER CHANGED IN BY ADMINISTRATOR
    PORTAL_SESSION_TIMEOUT_MINUTES = int(get_odoo_param("payg.portal_session_timeout_minutes", default=30))
    PORTAL_TIMEOUT_SECONDS = PORTAL_SESSION_TIMEOUT_MINUTES * 60
    
    response = HTMLResponse(content=html_content)
    response.set_cookie(
        key=PORTAL_COOKIE_NAME,
        value=token,
        max_age=PORTAL_TIMEOUT_SECONDS,
        httponly=True,
        samesite="lax",
        secure=True,
    )
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0, post-check=0, pre-check=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response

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
        accept_header = request.headers.get("accept", "")
        if "text/html" in accept_header:
            # Browser page navigation: redirect to login screen
            raise HTTPException(
                status_code=status.HTTP_303_SEE_OTHER,
                headers={"Location": "/portal/auth/login?msg=expired"}
            )
        # Background API / JSON fetch: return 401
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session expired or unauthorized",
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

def get_user_submission_domain(portal_user: dict) -> list:
    """
    Builds the Odoo search domain for submissions based on the user's role and associations.
    """
    user_type = (portal_user.get("x_user_type") or "").strip().lower()
    user_id = portal_user.get("id")

    # 1. Admin & Internal roles see everything
    if user_type in ["admin", "internal", "administrator"]:
        return []

    # 2. Fetch active associations for this user
    assoc_records = odoo.execute_kw(
        "x_payg_user_associatio",
        "search_read",
        [[("x_user_id", "=", user_id), ("x_active", "=", True)]],
        {"fields": ["x_association_type", "x_link_to"], "context": {"active_test": True}},
    )

    if not assoc_records:
        # If a scoped user has no associations assigned, show nothing
        return [("id", "=", False)]

    # 3. Filter based on Role and Association Type
    if "client" in user_type and "group" not in user_type:
        # PAYG Client: scope by specific submission reference/name
        submission_refs = [
            r["x_link_to"].strip()
            for r in assoc_records
            if r.get("x_association_type") == "submission_id" and r.get("x_link_to")
        ]
        if not submission_refs:
            return [("id", "=", False)]
        return [("x_name", "in", submission_refs)]

    else:
        # Broker & Client Group: scope by Form ID
        form_ids = [
            r["x_link_to"].strip()
            for r in assoc_records
            if r.get("x_association_type") == "form_id" and r.get("x_link_to")
        ]
        if not form_ids:
            return [("id", "=", False)]
        return [("x_form_id", "in", form_ids)]

