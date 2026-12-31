# routers/portal_auth.py

import io
import base64
import pyotp
import qrcode
import secrets
from datetime import datetime, timezone, timedelta

from fastapi import APIRouter, Request, HTTPException, Response, Form
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from services.odoo_client import odoo
from services.mailer import send_email_with_attachments
from utils.doc_helpers import get_html_branding_context
from core.config import (
    BASE_URL,
    PORTAL_TEMPLATES_DIR,
)

from utils.portal_deps import (
    PORTAL_TOKEN_EXPIRY_HOURS,
    PORTAL_TOTP_ISSUER,
    PORTAL_COOKIE_NAME,
    PORTAL_USER_MODEL,
    get_user_by_token,
    PORTAL_PAGE_TITLE,
)

router = APIRouter(prefix="/portal/auth", tags=["Portal Authentication"])
templates = Jinja2Templates(directory=PORTAL_TEMPLATES_DIR)

class RequestLinkPayload(BaseModel):
    email: str


@router.get("/status")
async def auth_status(request: Request):
    """Checks if client has a valid portal session cookie."""
    token = request.cookies.get(PORTAL_COOKIE_NAME)
    user = get_user_by_token(token)

    if not user:
        return {"authenticated": False, "user": None}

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


def send_magic_link(record_id: int = None, email: str = None) -> dict:
    """Core logic: generates magic link token & expiry, saves to Odoo, and emails user.
    
    Can be called directly by Python functions or by the webhook route below.
    """
    target_email = (email or "").strip().lower()

    domain = [("x_active", "=", True)]
    if record_id:
        domain.append(("id", "=", int(record_id)))
    elif target_email and "@" in target_email:
        domain.append(("x_email_address", "=", target_email))
    else:
        raise HTTPException(status_code=400, detail="Missing valid email or record ID.")

    users = odoo.execute_kw(
        PORTAL_USER_MODEL,
        "search_read",
        [domain],
        {"fields": ["id", "x_name", "x_email_address", "x_totp_enabled"], "limit": 1},
    )

    if not users:
        return {
            "success": True,
            "message": "If this email is registered, a secure login link has been dispatched.",
        }

    user = users[0]

    # Guard: skip if 2FA already active
    if user.get("x_totp_enabled"):
        return {
            "success": False,
            "message": "This account is already activated. Please log in using your authenticator app.",
            "already_active": True,
        }

    # Generate secure token & expiry
    token = secrets.token_urlsafe(32)
    expiry = datetime.now(timezone.utc) + timedelta(hours=PORTAL_TOKEN_EXPIRY_HOURS)
    expiry_str = expiry.strftime("%Y-%m-%d %H:%M:%S")

    odoo.execute_kw(
        PORTAL_USER_MODEL,
        "write",
        [
            [user["id"]],
            {"x_invite_token": token, "x_invite_expires_at": expiry_str},
        ],
    )

    base_url = BASE_URL.rstrip("/")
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

    send_email_with_attachments(
        to_email=user["x_email_address"],
        subject="Activate your BrinaBio PAYG Portal Account",
        html_content=email_html,
        attachments=None,
        sender_name="PAYG Administrator",
        sender_email="noreply-payg-admin@brinamedical.com",
    )

    return {
        "success": True,
        "message": "If this email is registered, a secure login link has been dispatched.",
    }


@router.post("/request-link")
async def request_magic_link(request: Request):
    """Webhook: delegates to send_magic_link."""
    try:
        body = await request.json()
    except Exception:
        body = {}

    target_email = (body.get("email") or body.get("x_email_address") or "").strip().lower()
    record_id = body.get("id") or body.get("_id")

    return send_magic_link(record_id=record_id, email=target_email)


@router.get("/verify", response_class=HTMLResponse)
def verify_activation_link(request: Request, token: str):
    """Displays 2FA QR code setup screen from magic link."""
    if not token or not token.strip():
        raise HTTPException(status_code=400, detail="Missing invitation token.")

    users = odoo.search_read(
        PORTAL_USER_MODEL,
        [("x_invite_token", "=", token.strip())],
        ["id", "x_name", "x_email_address", "x_totp_enabled", "x_totp_secret", "x_invite_expires_at"],
    )
    if not users:
        raise HTTPException(status_code=401, detail="Invalid or already used activation link.")

    user = users[0]

    # Validate token expiry
    if user.get("x_invite_expires_at"):
        try:
            expiry_dt = datetime.fromisoformat(
                user["x_invite_expires_at"].replace(" ", "T")
            ).replace(tzinfo=timezone.utc)
            if datetime.now(timezone.utc) > expiry_dt:
                raise HTTPException(status_code=401, detail="This activation link has expired.")
        except HTTPException:
            raise
        except Exception:
            pass

    if user.get("x_totp_enabled"):
        return RedirectResponse(url="/portal/auth/login", status_code=303)

    secret = user.get("x_totp_secret")
    if not secret:
        secret = pyotp.random_base32()
        odoo.write(PORTAL_USER_MODEL, user["id"], {"x_totp_secret": secret})

    totp_uri = pyotp.totp.TOTP(secret).provisioning_uri(
        name=user["x_email_address"],
        issuer_name=PORTAL_TOTP_ISSUER,
    )
    qr_img = qrcode.make(totp_uri)
    img_buffer = io.BytesIO()
    qr_img.save(img_buffer, format="PNG")
    qr_code_b64 = base64.b64encode(img_buffer.getvalue()).decode("utf-8")

    branding = get_html_branding_context()
    template = templates.get_template("portal_2fa_setup.html")
    html_content = template.render(
        request=request,
        token=token,
        email_address=user["x_email_address"],
        user_name=user.get("x_name", "Portal User"),
        page_title=PORTAL_PAGE_TITLE,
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
    """Validates first TOTP code, enables 2FA, sets cookie, redirects to dashboard."""
    users = odoo.search_read(
        PORTAL_USER_MODEL,
        [("x_invite_token", "=", token.strip())],
        ["id", "x_name", "x_email_address", "x_totp_secret"],
    )
    if not users:
        raise HTTPException(status_code=401, detail="Invalid token or activation session expired.")

    user = users[0]
    secret = user.get("x_totp_secret") or ""
    totp = pyotp.TOTP(secret)

    if not totp.verify(totp_code.strip()):
        branding = get_html_branding_context()
        totp_uri = totp.provisioning_uri(name=user["x_email_address"], issuer_name=PORTAL_TOTP_ISSUER)
        qr_img = qrcode.make(totp_uri)
        buf = io.BytesIO()
        qr_img.save(buf, format="PNG")
        qr_b64 = base64.b64encode(buf.getvalue()).decode("utf-8")

        template = templates.get_template("2fa_setup.html")
        return HTMLResponse(
            template.render(
                request=request,
                token=token,
                email_address=user["x_email_address"],
                user_name=user.get("x_name", "Portal User"),
                page_title=PORTAL_PAGE_TITLE,
                totp_secret=secret,
                qr_code_b64=qr_b64,
                error="Invalid 6-digit code. Please check your authenticator app and try again.",
                **branding,
            ),
            status_code=400,
        )

    session_token = secrets.token_urlsafe(32)
    session_expiry = datetime.now(timezone.utc) + timedelta(hours=PORTAL_TOKEN_EXPIRY_HOURS)
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    odoo.write(
        PORTAL_USER_MODEL,
        user["id"],
        {
            "x_totp_enabled": True,
            "x_last_login": now_str,
            "x_invite_token": session_token,
            "x_invite_expires_at": session_expiry.strftime("%Y-%m-%d %H:%M:%S"),
        },
    )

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


@router.get("/login", response_class=HTMLResponse)
def show_login_page(request: Request, error: str = None):
    """Renders login page."""
    branding = get_html_branding_context()
    template = templates.get_template("login.html")
    return template.render(request=request, error=error, **branding)


@router.post("/login")
def process_login(request: Request, email: str = Form(...), totp_code: str = Form(...)):
    """Validates user email and TOTP code."""
    clean_email = email.strip().lower()
    clean_code = totp_code.strip()

    users = odoo.search_read(
        PORTAL_USER_MODEL,
        [("x_email_address", "=", clean_email), ("x_active", "=", True)],
        ["id", "x_name", "x_email_address", "x_totp_enabled", "x_totp_secret"],
    )

    branding = get_html_branding_context()
    template = templates.get_template("login.html")

    if not users:
        return HTMLResponse(
            template.render(request=request, email=clean_email, error="Invalid email address or account inactive.", **branding),
            status_code=400,
        )

    user = users[0]

    if not user.get("x_totp_enabled") or not user.get("x_totp_secret"):
        return HTMLResponse(
            template.render(
                request=request,
                email=clean_email,
                error="Account has not been activated. Please use the activation link sent by your administrator.",
                **branding,
            ),
            status_code=400,
        )

    totp = pyotp.TOTP(user["x_totp_secret"])
    if not totp.verify(clean_code):
        return HTMLResponse(
            template.render(request=request, email=clean_email, error="Invalid 6-digit code.", **branding),
            status_code=400,
        )

    session_token = secrets.token_urlsafe(32)
    session_expiry = datetime.now(timezone.utc) + timedelta(hours=PORTAL_TOKEN_EXPIRY_HOURS)
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    odoo.write(
        PORTAL_USER_MODEL,
        user["id"],
        {
            "x_last_login": now_str,
            "x_invite_token": session_token,
            "x_invite_expires_at": session_expiry.strftime("%Y-%m-%d %H:%M:%S"),
        },
    )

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


@router.post("/logout")
async def logout(request: Request):
    """Invalidates session in Odoo and clears cookie."""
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

    response = RedirectResponse(url="/portal/auth/login", status_code=303)
    response.delete_cookie(
        key=PORTAL_COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="lax",
        secure=True,
    )
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    return response
