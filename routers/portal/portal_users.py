# routers/portal/portal_users.py

from datetime import datetime
import logging
from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from typing import List, Optional
from pydantic import BaseModel

from core.config import (
    PORTAL_TEMPLATES_DIR,
)

from services.odoo_client import odoo

from services.odoo_helpers import (
    get_odoo_selection_map,
    get_odoo_selection_options,
    post_chatter_note,
)

from utils.portal_deps import (
    get_current_portal_user,
    get_portal_base_context,
    PORTAL_USER_MODEL,
)

from routers.portal.portal_auth import send_magic_link

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/portal/users", tags=["Portal User Management"])
templates = Jinja2Templates(directory=PORTAL_TEMPLATES_DIR)

class UserSavePayload(BaseModel):
    user_id: Optional[int] = None  # None for Add, int for Edit
    name: str
    email: str
    role: str
    active: bool
    associations: List[str] = []   # e.g. ["form_1", "form_2"] or ["PAYG-001"]

def require_admin_user(user: dict = Depends(get_current_portal_user)) -> dict:
    """Ensures the authenticated portal user has admin privileges."""
    user_type = (user.get("x_user_type") or "").strip().lower()
    if user_type != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied. Administrator privileges required.",
        )
    return user


@router.get("", response_class=HTMLResponse)
async def show_users_page(
    request: Request,
    current_user: dict = Depends(require_admin_user),
):
    """Renders the User Management list page."""
    base_ctx = get_portal_base_context(request=request, user=current_user, odoo=odoo)

    # 1. Fetch selection labels for roles dynamically from Odoo
    role_map = get_odoo_selection_map(PORTAL_USER_MODEL, "x_user_type")
    role_options = get_odoo_selection_options(PORTAL_USER_MODEL, "x_user_type")

    # Convert [['admin', 'Administrator'], ...] -> [{'value': 'admin', 'label': 'Administrator'}, ...]
    role_options = [{"value": item[0], "label": item[1]} for item in role_options]

    # print(f"DEBUG ROLE OPTIONS: {role_options}", flush=True)
    # print(f"DEBUG ROLE MAP: {role_map}", flush=True)
    
    
    # 2. Query all portal users from Odoo (including inactive/archived)
    fields = [
        "id",
        "x_name",
        "x_email_address",
        "x_user_type",
        "x_active",
        "x_totp_enabled",
        "x_last_login",
    ]
    raw_users = odoo.execute_kw(
        PORTAL_USER_MODEL,
        "search_read",
        [[]],
        {
            "fields": fields,
            "order": "x_name asc",
            "context": {"active_test": False},
        },
    )

    # 3. Format records for display
    users_list = []
    for u in raw_users:
        last_login_raw = u.get("x_last_login") or ""
        last_login_iso = ""
        if last_login_raw:
            try:
                dt = datetime.strptime(last_login_raw, "%Y-%m-%d %H:%M:%S")
                last_login_iso = dt.strftime("%Y-%m-%dT%H:%M:%SZ")
            except Exception:
                last_login_iso = ""

        role_raw = u.get("x_user_type") or ""
        is_active = bool(u.get("x_active"))

        users_list.append({
            "id": u["id"],
            "x_name": u.get("x_name") or "",
            "x_email_address": u.get("x_email_address") or "",
            "x_user_type": role_raw,
            "role_label": role_map.get(role_raw, role_raw.capitalize() if role_raw else "-"),
            "x_active": is_active,
            "x_totp_enabled": bool(u.get("x_totp_enabled")),
            "x_last_login": last_login_raw,
            "last_login_iso": last_login_iso,
        })

    # Sort active users first (by name), then inactive users (by name)
    users_list.sort(key=lambda u: (not u["x_active"], u["x_name"].lower()))

    context = {
        **base_ctx,
        "users": users_list,
        "role_options": role_options,
        "active_nav": "users",
        "banner_title": "User Management",
    }
  
    return templates.TemplateResponse(
        request=request,
        name="users.html",
        context=context,
    )


@router.post("/invite", response_class=JSONResponse)
async def invite_user(
    x_name: str = Form(...),
    x_email_address: str = Form(...),
    x_user_type: str = Form(...),
    current_user: dict = Depends(require_admin_user),
):
    """Creates a new user record in Odoo and dispatches the invite email."""
    cleaned_email = x_email_address.strip().lower()
    cleaned_name = x_name.strip()

    # Check if email already exists
    existing = odoo.execute_kw(
        PORTAL_USER_MODEL,
        "search_count",
        [[("x_email_address", "=", cleaned_email)]],
        {"context": {"active_test": False}},
    )
    if existing > 0:
        return JSONResponse(
            status_code=400,
            content={"success": False, "message": "A user with this email address already exists."},
        )

    # Create user in Odoo
    new_user_id = odoo.execute_kw(
        PORTAL_USER_MODEL,
        "create",
        [{
            "x_name": cleaned_name,
            "x_email_address": cleaned_email,
            "x_user_type": x_user_type,
            "x_active": True,
            "x_totp_enabled": False,
        }],
    )

    # Dispatch invite link via shared mailer workflow
    dispatch_res = send_magic_link(record_id=new_user_id, email=cleaned_email)

    return JSONResponse({
        "success": True,
        "message": f"User {cleaned_name} created. Invitation email sent.",
        "user_id": new_user_id,
    })


@router.post("/{user_id}/update", response_class=JSONResponse)
async def update_user(
    user_id: int,
    x_name: str = Form(...),
    x_user_type: str = Form(...),
    current_user: dict = Depends(require_admin_user),
):
    """Updates basic details (name and role) for a user."""
    odoo.execute_kw(
        PORTAL_USER_MODEL,
        "write",
        [[user_id], {
            "x_name": x_name.strip(),
            "x_user_type": x_user_type.strip(),
        }],
    )
    return JSONResponse({"success": True, "message": "User updated successfully."})


@router.post("/{user_id}/toggle-status", response_class=JSONResponse)
async def toggle_user_status(
    user_id: int,
    current_user: dict = Depends(require_admin_user),
):
    """Activates or deactivates a user.
    Deactivation clears 2FA and resets invite token.
    """
    records = odoo.execute_kw(
        PORTAL_USER_MODEL,
        "read",
        [[user_id], ["x_active"]],
        {"context": {"active_test": False}},
    )
    if not records:
        raise HTTPException(status_code=404, detail="User not found.")

    current_status = bool(records[0].get("x_active"))
    new_status = not current_status

    vals = {"x_active": new_status}
    
    # If deactivating, wipe 2FA and invite token
    if not new_status:
        vals["x_totp_enabled"] = False
        vals["x_totp_secret"] = False
        vals["x_invite_token"] = False

    odoo.execute_kw(
        PORTAL_USER_MODEL,
        "write",
        [[user_id], vals],
        {"context": {"active_test": False}},
    )

    status_str = "activated" if new_status else "deactivated"
    admin_name = current_user.get("x_name")
    admin_email = current_user.get("x_email_address")
    
    user_info = odoo.search_read(
        model=PORTAL_USER_MODEL,
        domain=[("id", "=", user_id)],
        fields=["x_name", "x_email_address"],
        limit=1
    ) 
    target_user = user_info[0]
    user_name = target_user.get("x_name")
    user_email = target_user.get("x_email_address")
    
    html_text = f"""
    <div style="font-family: arial; font-size: 13px;">
        <p><strong>Portal user updated by {admin_name} ({admin_email}):</strong></p>
        <ul style="padding-left: 20px;">
             <strong>{user_name}</strong> ({user_email}) has been <strong>{status_str}</strong>
        </ul>
    </div>
    """    

    post_chatter_note(
        model=PORTAL_USER_MODEL,
        record_id=user_id,
        body_html=html_text,
    )
    
    return JSONResponse({
        "success": True,
        "active": new_status,
        "message": f"User has been {status_str}.",
    })


@router.post("/{user_id}/delete", response_class=JSONResponse)
async def delete_user(
    user_id: int,
    current_user: dict = Depends(require_admin_user),
):
    """Permanently deletes a user record from Odoo."""
    # Prevent self-deletion
    if current_user.get("id") == user_id:
        return JSONResponse(
            status_code=400,
            content={"success": False, "message": "You cannot delete your own account."},
        )

    try:
        odoo.execute_kw(
            PORTAL_USER_MODEL,
            "unlink",
            [[user_id]],
            {"context": {"active_test": False}},
        )
        return JSONResponse({
            "success": True,
            "message": "User permanently deleted.",
        })
    except Exception as e:
        logger.error("Failed to delete user ID %s: %s", user_id, str(e))
        return JSONResponse(
            status_code=500,
            content={"success": False, "message": "Could not delete user record."},
        )


@router.post("/{user_id}/reset-2fa", response_class=JSONResponse)
async def reset_user_2fa(
    user_id: int,
    current_user: dict = Depends(require_admin_user),
):
    """Resets 2FA credentials and sends a fresh activation link."""
    odoo.execute_kw(
        PORTAL_USER_MODEL,
        "write",
        [[user_id], {
            "x_totp_enabled": False,
            "x_totp_secret": False,
        }],
        {"context": {"active_test": False}},
    )

    res = send_magic_link(record_id=user_id)

    admin_name = current_user.get("x_name")
    admin_email = current_user.get("x_email_address")

    user_info = odoo.search_read(
        model=PORTAL_USER_MODEL,
        domain=[("id", "=", user_id)],
        fields=["x_name", "x_email_address"],
        limit=1
    ) 
    target_user = user_info[0]
    user_name = target_user.get("x_name")
    user_email = target_user.get("x_email_address")
    
    html_text = f"""
    <div style="font-family: arial; font-size: 13px;">
        <p><strong>Portal user updated by {admin_name} ({admin_email}):</strong></p>
        <ul style="padding-left: 20px;">
             <strong>{user_name}</strong> ({user_email}) has <strong>Reset 2FA</strong>
        </ul>
    </div>
    """    

    post_chatter_note(
        model=PORTAL_USER_MODEL,
        record_id=user_id,
        body_html=html_text,
    )
    
    return JSONResponse(res)
