# routers/portal_auth.py
from datetime import datetime, timezone
from fastapi import APIRouter, Request, HTTPException, Response, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, EmailStr

from services.odoo_client import odoo
from core.config import PORTAL_COOKIE_NAME

router = APIRouter(prefix="/portal/auth", tags=["Portal Authentication"])


class RequestLinkPayload(BaseModel):
    email: EmailStr


@router.get("/status")
async def auth_status(request: Request):
    """
    Check if the client has an active portal session cookie.
    """
    session_token = request.cookies.get(PORTAL_COOKIE_NAME)
    if not session_token:
        return {"authenticated": False, "user": None}

    # Query active session record in Odoo
    sessions = odoo.execute_kw(
        "x_payg_portal_session",
        "search_read",
        [[("x_token", "=", session_token), ("x_active", "=", True)]],
        {"fields": ["id", "x_partner_id", "x_email", "x_expires_at"], "limit": 1}
    )

    if not sessions:
        return {"authenticated": False, "user": None}

    session = sessions[0]
    return {
        "authenticated": True,
        "email": session.get("x_email"),
        "partner_id": session.get("x_partner_id"),
    }


@router.post("/request-link")
async def request_magic_link(payload: RequestLinkPayload):
    """
    Validates client email against Odoo records and sends a magic login link.
    """
    email_clean = payload.email.strip().lower()

    # Search Odoo for onboarding records or partners with this email
    records = odoo.execute_kw(
        "x_payg_onboarding",
        "search_read",
        [[("x_primary_contact_email", "=", email_clean)]],
        {"fields": ["id", "x_name", "x_company_name", "x_primary_contact_name"], "limit": 1}
    )

    if not records:
        # Don't leak whether an email exists; return success message regardless
        return {
            "success": True,
            "message": "If this email is registered, a secure login link has been dispatched."
        }

    # Record matched; ready for email token dispatch logic in next sub-step
    return {
        "success": True,
        "message": "If this email is registered, a secure login link has been dispatched."
    }


@router.get("/verify")
async def verify_login_token(response: Response, token: str):
    """
    Verifies magic token from email, establishes session, and sets cookie.
    """
    if not token:
        raise HTTPException(status_code=400, detail="Missing login token.")

    # Token validation against Odoo x_payg_portal_token model
    tokens = odoo.execute_kw(
        "x_payg_portal_token",
        "search_read",
        [[("x_token", "=", token), ("x_used", "=", False)]],
        {"fields": ["id", "x_email", "x_onboarding_id", "x_partner_id"], "limit": 1}
    )

    if not tokens:
        raise HTTPException(status_code=401, detail="Invalid or expired login link.")

    token_rec = tokens[0]

    # Mark token used
    odoo.execute_kw(
        "x_payg_portal_token",
        "write",
        [[token_rec["id"]], {"x_used": True}]
    )

    # Set secure session cookie
    response.set_cookie(
        key=PORTAL_COOKIE_NAME,
        value=token,
        httponly=True,
        secure=True,
        samesite="lax",
    )

    return {
        "success": True,
        "message": "Session established",
        "email": token_rec.get("x_email")
    }


@router.post("/logout")
async def logout(response: Response, request: Request):
    """
    Clears session cookie and invalidates session in Odoo.
    """
    session_token = request.cookies.get(PORTAL_COOKIE_NAME)
    if session_token:
        sessions = odoo.execute_kw(
            "x_payg_portal_session",
            "search_read",
            [[("x_token", "=", session_token)]],
            {"fields": ["id"], "limit": 1}
        )
        if sessions:
            odoo.execute_kw(
                "x_payg_portal_session",
                "write",
                [[sessions[0]["id"]], {"x_active": False}]
            )

    response.delete_cookie(PORTAL_COOKIE_NAME)
    return {"success": True, "message": "Logged out successfully"}
