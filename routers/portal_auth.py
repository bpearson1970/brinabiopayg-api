# routers/portal_auth.py

import io
import os
import base64
import pyotp
import qrcode
import secrets

from datetime import datetime, timezone, timedelta
from fastapi import APIRouter, Request, HTTPException, Response, Form, Query
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from services.odoo_client import odoo
from core.config import (
    PORTAL_COOKIE_NAME,
    PORTAL_TOKEN_EXPIRY_HOURS,
    PORTAL_SESSION_SECRET,
    API_BASE_URL,
    PORTAL_TOTP_ISSUER,
)
from services.mailer import send_email_with_attachments
from utils.doc_helpers import get_html_branding_context
from services.dashboard_service import load_user_dashboard
from services.dashboard_service import fetch_submissions_metrics
from services.dashboard_service import fetch_submissions_metrics, fetch_submissions_drilldown


router = APIRouter(prefix="/portal/auth", tags=["Portal Authentication"])
templates = Jinja2Templates(directory="templates")

PORTAL_USER_MODEL = "x_payg_portal_users"
VERSION_MODEL = "x_payg_version"
PORTAL_TIMEOUT_MINUTES = int(os.getenv("PORTAL_SESSION_TIMEOUT_MINUTES", "60"))
PORTAL_TIMEOUT_SECONDS = PORTAL_TIMEOUT_MINUTES * 60

class RequestLinkPayload(BaseModel):
    email: str


@router.get("/status")
async def auth_status(request: Request):
    """
    Checks if client has a valid portal session cookie.
    """
    token = request.cookies.get(PORTAL_COOKIE_NAME)
    if not token:
        return {"authenticated": False, "user": None}

    # Verify active user by token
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
                "x_invite_expires_at",
                "x_totp_enabled",
            ],
            "limit": 1,
        },
    )

    if not users:
        return {"authenticated": False, "user": None}

    user = users[0]

    # Check token expiry if present
    if user.get("x_invite_expires_at"):
        try:
            expiry = datetime.strptime(
                user["x_invite_expires_at"], "%Y-%m-%d %H:%M:%S"
            ).replace(tzinfo=timezone.utc)
            if datetime.now(timezone.utc) > expiry:
                return {"authenticated": False, "user": None, "reason": "expired"}
        except Exception:
            pass
    
    return {
        "authenticated": True,
        "user": {
            "id": user["id"],
            "name": user.get("x_name"),
            "email": user.get("x_email_address"),
            "user_type": user.get("x_user_type"),
            "x_totp_enabled": user.get("x_totp_enabled", False),
        },
    }


@router.post("/request-link")
async def request_magic_link(request: Request):
    """
    Finds the Portal User by email or Odoo record ID,
    generates token & expiry, saves to Odoo, and dispatches link.
    """
    try:
        body = await request.json()
    except Exception:
        body = {}

    print("\n" + "=" * 50, flush=True)
    print(
        f"[AUTH REQUEST-LINK] Received call from: {request.client.host if request.client else 'unknown'}",
        flush=True,
    )
    print(f"[AUTH REQUEST-LINK] Payload: {body}", flush=True)
    print("=" * 50 + "\n", flush=True)

    target_email = (
        body.get("email") or body.get("x_email_address") or ""
    ).strip().lower()

    record_id = body.get("id") or body.get("_id")

    domain = [("x_active", "=", True)]
    if record_id:
        domain.append(("id", "=", int(record_id)))
    elif target_email and "@" in target_email:
        domain.append(("x_email_address", "=", target_email))
    else:
        print("[AUTH REQUEST-LINK] ERROR: No valid email or ID provided.", flush=True)
        raise HTTPException(status_code=400, detail="Missing valid email or record ID.")

    users = odoo.execute_kw(
        PORTAL_USER_MODEL,
        "search_read",
        [domain],
        {"fields": ["id", "x_name", "x_email_address", "x_totp_enabled"], "limit": 1},
    )

    if not users:
        print(f"[AUTH REQUEST-LINK] User not found for domain: {domain}", flush=True)
        return {
            "success": True,
            "message": "If this email is registered, a secure login link has been dispatched.",
        }

    user = users[0]

    # --- GUARD: Do not send activation email if 2FA is already active ---
    if user.get("x_totp_enabled"):
        print(f"[AUTH REQUEST-LINK] User {user.get('x_email_address')} already has 2FA enabled. Skipping email.", flush=True)
        return {
            "success": False,
            "message": "This account is already activated. Please log in using your authenticator app.",
            "already_active": True
        }
    # --------------------------------------------------------------------
    
    print(
        f"[AUTH REQUEST-LINK] Found user: {user.get('x_name')} ({user.get('x_email_address')})",
        flush=True,
    )

    # Generate secure token & expiry
    token = secrets.token_urlsafe(32)
    expiry = datetime.now(timezone.utc) + timedelta(hours=PORTAL_TOKEN_EXPIRY_HOURS)
    expiry_str = expiry.strftime("%Y-%m-%d %H:%M:%S")

    odoo.execute_kw(
        PORTAL_USER_MODEL,
        "write",
        [
            [user["id"]],
            {
                "x_invite_token": token,
                "x_invite_expires_at": expiry_str,
            },
        ],
    )

    # Build activation link using dynamic API_BASE_URL
    base_url = API_BASE_URL.rstrip("/")
    login_url = f"{base_url}/portal/auth/verify?token={token}"
    user_name = user.get("x_name") or "Unknown"
    branding_context = get_html_branding_context()

    template = templates.get_template("magic_link_email.html")
    email_html = template.render(
        user_name=user_name,
        email_address=user["x_email_address"],
        magic_link=login_url,
        expiry_hours=PORTAL_TOKEN_EXPIRY_HOURS,
        **branding_context,
    )

    mail_result = send_email_with_attachments(
        to_email=user["x_email_address"],
        subject="Activate your BrinaBio PAYG Portal Account",
        html_content=email_html,
        attachments=None,
        sender_name="PAYG Administrator",
        sender_email="noreply-payg-admin@brinamedical.com",
    )

    print(f"[GRAPH SEND RESULT] {mail_result}", flush=True)

    return {
        "success": True,
        "message": "If this email is registered, a secure login link has been dispatched.",
    }


############################################
## 2FA SETUP & ACTIVATION
############################################

@router.get("/verify", response_class=HTMLResponse)
def verify_activation_link(request: Request, token: str):
    """
    Called when user clicks the magic link in the invitation email.
    If 2FA is not active, displays the QR code setup screen.
    """
    if not token or not token.strip():
        raise HTTPException(status_code=400, detail="Missing invitation token.")

    users = odoo.search_read(
        PORTAL_USER_MODEL,
        [("x_invite_token", "=", token.strip())],
        [
            "id",
            "x_name",
            "x_email_address",
            "x_totp_enabled",
            "x_totp_secret",
            "x_invite_expires_at",
        ],
    )
    if not users:
        raise HTTPException(
            status_code=401, detail="Invalid or already used activation link."
        )

    user = users[0]

    # Validate token expiry
    if user.get("x_invite_expires_at"):
        try:
            expiry_dt = datetime.fromisoformat(
                user["x_invite_expires_at"].replace(" ", "T")
            ).replace(tzinfo=timezone.utc)
            if datetime.now(timezone.utc) > expiry_dt:
                raise HTTPException(
                    status_code=401,
                    detail="This activation link has expired. Please request a new one.",
                )
        except HTTPException:
            raise
        except Exception:
            pass

    # If 2FA is already active, direct user to regular login
    if user.get("x_totp_enabled"):
        return RedirectResponse(url="/portal/auth/login", status_code=303)

    # Generate or reuse TOTP secret
    secret = user.get("x_totp_secret")
    if not secret:
        secret = pyotp.random_base32()
        odoo.write(PORTAL_USER_MODEL, user["id"], {"x_totp_secret": secret})

    # Generate QR Code
    totp_uri = pyotp.totp.TOTP(secret).provisioning_uri(
        name=user["x_email_address"],
        issuer_name=PORTAL_TOTP_ISSUER,
    )
    qr_img = qrcode.make(totp_uri)
    img_buffer = io.BytesIO()
    qr_img.save(img_buffer, format="PNG")
    qr_code_b64 = base64.b64encode(img_buffer.getvalue()).decode("utf-8")

    # Render Activation Screen
    branding = get_html_branding_context()
    template = templates.get_template("portal_2fa_setup.html")
    html_content = template.render(
        request=request,
        token=token,
        email_address=user["x_email_address"],
        user_name=user.get("x_name", "Portal User"),
        totp_secret=secret,
        qr_code_b64=qr_code_b64,
        **branding,
    )
    return HTMLResponse(content=html_content)


@router.post("/activate-2fa")
def activate_2fa(
    request: Request,
    response: Response,
    token: str = Form(...),
    totp_code: str = Form(...),
):
    """
    Validates user's first 6-digit TOTP code.
    If valid:
      1. Enables 2FA and records login time.
      2. Rotates the invite token to a secure session token.
      3. Sets the secure session cookie and redirects to the dashboard.
    """
    users = odoo.search_read(
        PORTAL_USER_MODEL,
        [("x_invite_token", "=", token.strip())],
        ["id", "x_name", "x_email_address", "x_totp_secret"],
    )
    if not users:
        raise HTTPException(
            status_code=401, detail="Invalid token or activation session expired."
        )

    user = users[0]
    secret = user.get("x_totp_secret") or ""
    totp = pyotp.TOTP(secret)

    if not totp.verify(totp_code.strip()):
        branding = get_html_branding_context()
        totp_uri = totp.provisioning_uri(
            name=user["x_email_address"], issuer_name=PORTAL_TOTP_ISSUER
        )
        qr_img = qrcode.make(totp_uri)
        buf = io.BytesIO()
        qr_img.save(buf, format="PNG")
        qr_b64 = base64.b64encode(buf.getvalue()).decode("utf-8")

        template = templates.get_template("portal_2fa_setup.html")
        return HTMLResponse(
            template.render(
                request=request,
                token=token,
                email_address=user["x_email_address"],
                user_name=user.get("x_name", "Portal User"),
                totp_secret=secret,
                qr_code_b64=qr_b64,
                error="Invalid 6-digit code. Please check your authenticator app and try again.",
                **branding,
            ),
            status_code=400,
        )

    # 1. Generate a new session token so the invite link cannot be reused
    session_token = secrets.token_urlsafe(32)
    session_expiry = datetime.now(timezone.utc) + timedelta(
        hours=PORTAL_TOKEN_EXPIRY_HOURS
    )
    session_expiry_str = session_expiry.strftime("%Y-%m-%d %H:%M:%S")
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    odoo.write(
        PORTAL_USER_MODEL,
        user["id"],
        {
            "x_totp_enabled": True,
            "x_last_login": now_str,
            "x_invite_token": session_token,
            "x_invite_expires_at": session_expiry_str,
        },
    )

    # 2. Set the HTTP-only cookie and redirect to the dashboard
    redirect = RedirectResponse(url="/portal/dashboard", status_code=303)
    redirect.set_cookie(
        key=PORTAL_COOKIE_NAME,
        value=session_token,
        max_age=PORTAL_TOKEN_EXPIRY_HOURS * 3600,
        httponly=True,
        samesite="lax",
        secure=True,
    )
    return redirect

############################################
## PORTAL LOGIN
############################################

@router.get("/login", response_class=HTMLResponse)
def show_login_page(request: Request, error: str = None):
    """
    Renders the standard login page for users with 2FA activated.
    """
    branding = get_html_branding_context()
    template = templates.get_template("portal_login.html")
    return template.render(request=request, error=error, **branding)


@router.post("/login")
def process_login(
    request: Request,
    email: str = Form(...),
    totp_code: str = Form(...)
):
    """
    Standard login verification:
    Validates user email and TOTP code against Odoo credentials.
    """
    clean_email = email.strip().lower()
    clean_code = totp_code.strip()

    # Look up user in Odoo
    users = odoo.search_read(
        PORTAL_USER_MODEL,
        [("x_email_address", "=", clean_email), ("x_active", "=", True)],
        ["id", "x_name", "x_email_address", "x_totp_enabled", "x_totp_secret"]
    )

    branding = get_html_branding_context()
    template = templates.get_template("portal_login.html")

    if not users:
        return HTMLResponse(
            template.render(
                request=request,
                email=clean_email,
                error="Invalid email address or account inactive.",
                **branding
            ),
            status_code=400
        )

    user = users[0]

    # Verify user has completed 2FA enrollment
    if not user.get("x_totp_enabled") or not user.get("x_totp_secret"):
        return HTMLResponse(
            template.render(
                request=request,
                email=clean_email,
                error="Account has not been activated. Please use the activation link sent by your administrator.",
                **branding
            ),
            status_code=400
        )

    # Validate TOTP Code
    totp = pyotp.TOTP(user["x_totp_secret"])
    if not totp.verify(clean_code):
        return HTMLResponse(
            template.render(
                request=request,
                email=clean_email,
                error="Invalid 6-digit code. Please check your authenticator app and try again.",
                **branding
            ),
            status_code=400
        )

    # Issue session token and stamp login time
    session_token = secrets.token_urlsafe(32)
    session_expiry = datetime.now(timezone.utc) + timedelta(hours=PORTAL_TOKEN_EXPIRY_HOURS)
    session_expiry_str = session_expiry.strftime("%Y-%m-%d %H:%M:%S")
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    odoo.write(PORTAL_USER_MODEL, user["id"], {
        "x_last_login": now_str,
        "x_invite_token": session_token,
        "x_invite_expires_at": session_expiry_str
    })

    redirect = RedirectResponse(url="/portal/dashboard", status_code=303)
    redirect.set_cookie(
        key=PORTAL_COOKIE_NAME,
        value=session_token,
        max_age=PORTAL_TOKEN_EXPIRY_HOURS * 3600,
        httponly=True,
        samesite="lax",
        secure=True,
    )
    return redirect


############################################
## DASHBOARD
############################################

@router.get("/dashboard", response_class=HTMLResponse)
def show_dashboard(request: Request):
    """
    Renders the authenticated PAYG Portal Dashboard with:
    - Token authentication verification
    - Anti-caching headers (prevents browser 'Back' button exposure)
    - Dynamic version info from Odoo (x_payg_version)
    """
    token = request.cookies.get(PORTAL_COOKIE_NAME)
    if not token:
        return RedirectResponse(url="/portal/auth/login", status_code=303)

    # 1. Verify user session in Odoo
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
                "x_invite_expires_at"
            ],
            "limit": 1
        }
    )

    if not users:
        return RedirectResponse(url="/portal/auth/login", status_code=303)

    user = users[0]

    # Validate token expiry
    if user.get("x_invite_expires_at"):
        try:
            expiry = datetime.strptime(
                user["x_invite_expires_at"], "%Y-%m-%d %H:%M:%S"
            ).replace(tzinfo=timezone.utc)
            if datetime.now(timezone.utc) > expiry:
                return RedirectResponse(url="/portal/auth/login", status_code=303)
        except Exception:
            pass

    # 2. Fetch latest version from x_payg_version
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
                "limit": 1
            }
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
        print(f"[PORTAL DASHBOARD] Note: Could not fetch version from {VERSION_MODEL}: {e}", flush=True)

    # 3. Format ISO string for last login so browser JS converts it to local machine time
    last_login_iso = ""
    if user.get("x_last_login"):
        try:
            # Assumes Odoo stores in UTC
            dt = datetime.strptime(user["x_last_login"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
            last_login_iso = dt.isoformat()
        except Exception:
            last_login_iso = user["x_last_login"]

    # After user validation passes:
    new_expiry = datetime.now(timezone.utc) + timedelta(minutes=PORTAL_TIMEOUT_MINUTES)
    
    # Extend session in Odoo
    try:
        odoo.execute_kw(
            PORTAL_USER_MODEL,
            "write",
            [[user["id"]], {"x_invite_expires_at": new_expiry.strftime("%Y-%m-%d %H:%M:%S")}],
        )
    except Exception as e:
        print(f"[PORTAL SESSION] Warning updating session expiry: {e}", flush=True)
    
    branding = get_html_branding_context()
    template = templates.get_template("portal_dashboard.html")

    # Determine role (from Odoo x_user_type)
    user_type = user.get("x_user_type") or "internal"
    
    # Pass odoo connection and user dict to populate live counts
    dashboard_data = load_user_dashboard(odoo=odoo, user=user, client_group="all")
    
    html_content = template.render(
        request=request,
        page_title=dashboard_data.get("dashboard_title", "PAYG Portal Dashboard"),
        dashboard_rows=dashboard_data.get("rows", []),
        user_name=user.get("x_name", "Portal User"),
        last_login_iso=last_login_iso,
        app_version=app_version,
        version_date=version_date,
        timeout_minutes=PORTAL_TIMEOUT_MINUTES,
        **branding
    )

    response = HTMLResponse(content=html_content)

    # Refresh the browser cookie expiration
    response.set_cookie(
        key=PORTAL_COOKIE_NAME,
        value=token,
        max_age=PORTAL_TIMEOUT_SECONDS,
        httponly=True,
        samesite="lax",
        secure=True,
    )
    
    # 4. Return with strict anti-caching headers so hitting 'Back' forces revalidation
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0, post-check=0, pre-check=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response

@router.get("/api/dashboard/chart-data")
def get_chart_data(request: Request, chart_id: str = Query(...), period: str = Query("week")):
    # (Existing user & cookie check stays identical)
    chart_def = get_chart_def(chart_id)
    stage_cfg = chart_def.get("stage_config", {})
    metrics = fetch_pipeline_metrics(odoo, user, stage_cfg, period=period)

   # Preserve the order of columns defined in the JSON
    cols = chart_def.get("columns", [])
    series_data = [metrics.get(c["key"], 0) for c in cols]
    return JSONResponse({"series_data": series_data})
    
    token = request.cookies.get(PORTAL_COOKIE_NAME)
    if not token:
        return JSONResponse({"error": "Unauthorized"}, status_code=401)

    # Verify user session using your existing global odoo client
    users = odoo.execute_kw(
        PORTAL_USER_MODEL,
        "search_read",
        [[("x_invite_token", "=", token), ("x_active", "=", True)]],
        {
            "fields": ["id", "x_name", "x_email_address", "x_user_type"],
            "limit": 1,
        },
    )

    if not users:
        return JSONResponse({"error": "Unauthorized"}, status_code=401)

    user = users[0]

    if chart_id == "submissions_pipeline":
        data_dict = fetch_submissions_metrics(odoo, user, period=period)
        series_data = [
            data_dict.get("received", 0),
            data_dict.get("in_queue", 0),
            data_dict.get("processed", 0),
            data_dict.get("cancelled", 0),
        ]
        return JSONResponse({"series_data": series_data})

    return JSONResponse({"series_data": [0, 0, 0, 0]})

@router.get("/api/dashboard/drilldown")
def get_chart_drilldown(request: Request, chart_id: str = Query(...), column_key: str = Query(...), period: str = Query("week")):
    # (Existing user & cookie check stays identical)
    records = fetch_submissions_drilldown(odoo, user, column_key=column_key, period=period, chart_id=chart_id)
    return JSONResponse({"records": records, "count": len(records)})

    token = request.cookies.get(PORTAL_COOKIE_NAME)
    if not token:
        return JSONResponse({"error": "Unauthorized"}, status_code=401)

    users = odoo.execute_kw(
        PORTAL_USER_MODEL,
        "search_read",
        [[("x_invite_token", "=", token), ("x_active", "=", True)]],
        {
            "fields": ["id", "x_name", "x_email_address", "x_user_type"],
            "limit": 1,
        },
    )

    if not users:
        return JSONResponse({"error": "Unauthorized"}, status_code=401)

    user = users[0]

    if chart_id == "submissions_pipeline":
        records = fetch_submissions_drilldown(odoo, user, column_key=column_key, period=period)
        return JSONResponse({"records": records, "count": len(records)})

    return JSONResponse({"records": [], "count": 0})


############################################
## LOGOUT
############################################

@router.post("/logout")
async def logout(request: Request):
    """
    Clears session cookie, invalidates token in Odoo,
    and redirects user back to the login screen.
    """
    token = request.cookies.get(PORTAL_COOKIE_NAME)
    if token:
        try:
            users = odoo.execute_kw(
                PORTAL_USER_MODEL,
                "search_read",
                [[("x_invite_token", "=", token)]],
                {"fields": ["id"], "limit": 1},
            )
            if users:
                odoo.execute_kw(
                    PORTAL_USER_MODEL,
                    "write",
                    [[users[0]["id"]], {"x_invite_token": False}],
                )
        except Exception as e:
            print(f"[AUTH LOGOUT] Error invalidating token in Odoo: {e}", flush=True)

    # Redirect to login with status 303 (See Other) to transition cleanly from POST
    response = RedirectResponse(url="/portal/auth/login", status_code=303)
    response.delete_cookie(
        key=PORTAL_COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="lax",
        secure=True,
    )
    # Prevent caching the redirect
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    return response
