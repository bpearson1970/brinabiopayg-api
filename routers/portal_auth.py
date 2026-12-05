# routers/portal_auth.py

import io
import pyotp
import qrcode
import secrets
from datetime import datetime, timezone, timedelta
from fastapi import APIRouter, Request, HTTPException, Response, Form
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from services.odoo_client import odoo
from core.config import PORTAL_COOKIE_NAME, PORTAL_TOKEN_EXPIRY_HOURS, PORTAL_SESSION_SECRET, API_BASE_URL, PORTAL_TOTP_ISSUER
from services.mailer import send_email_with_attachments, render_email_template
from utils.doc_helpers import get_html_branding_context, get_email_branding_attachments # (adjust import path)

router = APIRouter(prefix="/portal/auth", tags=["Portal Authentication"])

# Update to "x_payg_portal_user" if that is the exact technical model name
PORTAL_USER_MODEL = "x_payg_portal_users"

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
    # 1. Print incoming request details for Render logs
    try:
        body = await request.json()
    except Exception:
        body = {}

    print("\n" + "="*50, flush=True)
    print(f"[AUTH REQUEST-LINK] Received call from: {request.client.host if request.client else 'unknown'}", flush=True)
    print(f"[AUTH REQUEST-LINK] Payload: {body}", flush=True)
    print("="*50 + "\n", flush=True)

    # 2. Extract email or Odoo ID flexibly
    target_email = (
        body.get("email") 
        or body.get("x_email_address") 
        or ""
    ).strip().lower()

    record_id = body.get("id") or body.get("_id")

    # 3. Find user in Odoo
    domain = [("x_active", "=", True)]
    if record_id:
        domain.append(("id", "=", int(record_id)))
    elif target_email and "@" in target_email:
        domain.append(("x_email_address", "=", target_email))
    else:
        print("[AUTH REQUEST-LINK] ERROR: No valid email or ID provided in payload.", flush=True)
        raise HTTPException(status_code=400, detail="Missing valid email or record ID.")

    users = odoo.execute_kw(
        PORTAL_USER_MODEL,
        "search_read",
        [domain],
        {"fields": ["id", "x_name", "x_email_address"], "limit": 1},
    )

    if not users:
        print(f"[AUTH REQUEST-LINK] User not found for domain: {domain}", flush=True)
        return {
            "success": True,
            "message": "If this email is registered, a secure login link has been dispatched.",
        }

    user = users[0]
    print(f"[AUTH REQUEST-LINK] Found user: {user.get('x_name')} ({user.get('x_email_address')})", flush=True)

    # 4. Generate secure token & expiry
    token = secrets.token_urlsafe(32)
    expiry = datetime.now(timezone.utc) + timedelta(hours=PORTAL_TOKEN_EXPIRY_HOURS)
    expiry_str = expiry.strftime("%Y-%m-%d %H:%M:%S")

    # 5. Write token and expiry to Odoo user record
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

    # 6. NOW 'token' exists, so we build the URL and send the email HERE:
    login_url = f"https://brinabiopayg-api-dev.onrender.com/portal/auth/verify?token={token}"
    user_name = user.get("x_name") or "Unknown"
    branding_context = get_html_branding_context()
    
    # Render clean HTML from the template file
    templates = Jinja2Templates(directory="templates")
    template = templates.get_template("magic_link_email.html")
    email_html = template.render(
        user_name=user_name,
        email_address=target_email,
        magic_link=login_url,
        expiry_hours=PORTAL_TOKEN_EXPIRY_HOURS,
        **branding_context  # <--- UNPACK HERE! Gives {{ header_logo }} and {{ footer_logo }} to Jinja
    )
    
    # Dispatch via MS Graph
    mail_result = send_email_with_attachments(
        to_email=user["x_email_address"],
        subject="Activate your BrinaBio PAYG Portal Account",
        html_content=email_html,
        attachments=None,  # <--- None required
        sender_name="PAYG Administrator",
        sender_email="noreply-payg-admin@brinamedical.com"
    )

    print(f"[GRAPH SEND RESULT] {mail_result}", flush=True)
    
    # Note: Email dispatch using your template will hook in here next
    return {
        "success": True,
        "message": "If this email is registered, a secure login link has been dispatched.",
    }


@router.get("/verify")
async def verify_login_token(response: Response, token: str):
    """
    Validates token from email, checks expiry, sets session cookie, and records last login.
    """
    if not token:
        raise HTTPException(status_code=400, detail="Missing token.")

    # Search user matching this token
    users = odoo.execute_kw(
        PORTAL_USER_MODEL,
        "search_read",
        [[("x_invite_token", "=", token), ("x_active", "=", True)]],
        {
            "fields": [
                "id",
                "x_name",
                "x_email_address",
                "x_invite_expires_at",
            ],
            "limit": 1,
        },
    )

    if not users:
        raise HTTPException(status_code=401, detail="Invalid or expired login link.")

    user = users[0]

    # Check token expiry
    if user.get("x_invite_token_expires_at"):
        try:
            expiry = datetime.strptime(
                user["x_invite_expires_at"], "%Y-%m-%d %H:%M:%S"
            ).replace(tzinfo=timezone.utc)
            if datetime.now(timezone.utc) > expiry:
                raise HTTPException(
                    status_code=401,
                    detail="Login link has expired. Please request a new one.",
                )
        except ValueError:
            pass

    # Update Last Login timestamp
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    update_vals = {}
    if "x_last_login" in user:
        update_vals["x_last_login"] = now_str

    if update_vals:
        odoo.execute_kw(PORTAL_USER_MODEL, "write", [[user["id"]], update_vals])

    # Set secure HTTP-only session cookie
    response.set_cookie(
        key=PORTAL_COOKIE_NAME,
        value=token,
        httponly=True,
        secure=True,
        samesite="lax",
        max_age=PORTAL_TOKEN_EXPIRY_HOURS * 3600,
    )

    return {
        "success": True,
        "message": f"Welcome back, {user.get('x_name')}",
        "user_id": user["id"],
        "email": user["x_email_address"],
    }


@router.post("/logout")
async def logout(response: Response, request: Request):
    """
    Clears session cookie and invalidates user token in Odoo.
    """
    token = request.cookies.get(PORTAL_COOKIE_NAME)
    if token:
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

    response.delete_cookie(PORTAL_COOKIE_NAME)
    return {"success": True, "message": "Logged out successfully."}


############################################
## 2FA SETUP
############################################

@router.get("/verify", response_class=HTMLResponse)
def verify_activation_link(request: Request, token: str):
    """
    Called when user clicks the magic link in the invitation email.
    If 2FA is not active, displays the QR code setup screen.
    """
    if not token or not token.strip():
        raise HTTPException(status_code=400, detail="Missing invitation token.")

    odoo = get_odoo_client()
    users = odoo.search_read(
        "x_payg_portal_users",
        [("x_invite_token", "=", token.strip())],
        ["id", "x_name", "x_email_address", "x_totp_enabled", "x_totp_secret", "x_token_expiry"]
    )
    if not users:
        raise HTTPException(status_code=401, detail="Invalid or already used activation link.")

    user = users[0]

    # Check token expiry
    if user.get("x_token_expiry"):
        # Parse UTC expiry
        expiry_dt = datetime.fromisoformat(user["x_token_expiry"].replace(" ", "T")).replace(tzinfo=timezone.utc)
        if datetime.now(timezone.utc) > expiry_dt:
            raise HTTPException(status_code=401, detail="This activation link has expired. Please request a new one.")

    # If 2FA is already active, this link shouldn't re-enroll; redirect to regular login
    if user.get("x_totp_enabled"):
        return RedirectResponse(url="/portal/login", status_code=303)

    # Generate or reuse TOTP secret
    secret = user.get("x_totp_secret")
    if not secret:
        secret = pyotp.random_base32()
        odoo.write("x_payg_portal_users", [user["id"]], {"x_totp_secret": secret})

    # Generate QR Code
    totp_uri = pyotp.totp.TOTP(secret).provisioning_uri(
        name=user["x_email_address"],
        issuer_name=PORTAL_TOTP_ISSUER
    )
    qr_img = qrcode.make(totp_uri)
    img_buffer = io.BytesIO()
    qr_img.save(img_buffer, format="PNG")
    qr_code_b64 = base64.b64encode(img_buffer.getvalue()).decode("utf-8")

    # Render Activation Screen
    branding = get_html_branding_context()
    template = templates.get_template("portal_2fa_setup.html")
    return template.render(
        request=request,
        token=token,
        email_address=user["x_email_address"],
        user_name=user.get("x_name", "Portal User"),
        totp_secret=secret,
        qr_code_b64=qr_code_b64,
        **branding
    )

@router.post("/activate-2fa")
def activate_2fa(
    request: Request,
    response: Response,
    token: str = Form(...),
    totp_code: str = Form(...)
):
    """
    Validates user's first 6-digit TOTP code.
    If valid -> enables 2FA, stamps Last Login, clears token, and establishes session.
    """
    odoo = get_odoo_client()
    users = odoo.search_read(
        "x_payg_portal_users",
        [("x_invite_token", "=", token.strip())],
        ["id", "x_name", "x_email_address", "x_totp_secret"]
    )
    if not users:
        raise HTTPException(status_code=401, detail="Invalid token or session expired.")

    user = users[0]
    secret = user.get("x_totp_secret")
    totp = pyotp.TOTP(secret)

    if not totp.verify(totp_code.strip()):
        # Invalid code: re-render screen with error
        branding = get_html_branding_context()
        totp_uri = totp.provisioning_uri(name=user["x_email_address"], issuer_name="BrinaBio PAYG")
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
                **branding
            ),
            status_code=400
        )

    # 1. Update Odoo: 2FA Active = True, Last Login = now, Clear token
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    odoo.write("x_payg_portal_users", [user["id"]], {
        "x_totp_enabled": True,
        "x_last_login": now_str,
        "x_invite_token": False,
        "x_token_expiry": False
    })

    # 2. Issue authenticated session (cookie signed using PORTAL_SESSION_SECRET)
    # Redirect directly into the portal dashboard
    redirect = RedirectResponse(url="/portal/dashboard", status_code=303)
    # (Here we set the HTTP-only cookie using PORTAL_COOKIE_NAME)
    return redirect
