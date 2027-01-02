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

USER_ASSOC_MODEL = "x_payg_user_associatio"

def require_admin_user(user: dict = Depends(get_current_portal_user)) -> dict:
    """Ensures the authenticated portal user has admin privileges."""
    user_type = (user.get("x_user_type") or "").strip().lower()
    if user_type != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied. Administrator privileges required.",
        )
    return user

def _sync_user_associations(user_id: int, user_type: str, associations_str: Optional[str]) -> List[str]:
    """
    Synchronizes associations in x_payg_user_associatio.
    Returns the list of cleaned association tags saved.
    """
    # Parse comma-separated strings
    new_links = []
    if associations_str:
        new_links = [item.strip() for item in associations_str.split(",") if item.strip()]

    # Unlink any existing records for this user
    existing_ids = odoo.execute_kw(
        USER_ASSOC_MODEL,
        "search",
        [[("x_user_id", "=", user_id)]],
        {"context": {"active_test": False}},
    )
    if existing_ids:
        odoo.execute_kw(USER_ASSOC_MODEL, "unlink", [existing_ids])

    # If Admin or Internal, associations are not required
    normalized_type = user_type.strip().lower()
    if normalized_type in ["admin", "internal"]:
        return []

    # Dynamic selection inspection fallback
    # Maps role to your exact Odoo keys: 'form_id' or 'submission_id'
    assoc_type = "form_id"
    if "client" in normalized_type and "group" not in normalized_type:
        assoc_type = "submission_id"

    # Verify against actual selection options defined in Odoo
    try:
        valid_options = [opt[0] for opt in get_odoo_selection_options(USER_ASSOC_MODEL, "x_association_type")]
        if valid_options and assoc_type not in valid_options:
            # Fallback to the closest match if named slightly differently
            matched = [opt for opt in valid_options if assoc_type.split("_")[0] in opt]
            if matched:
                assoc_type = matched[0]
    except Exception as e:
        logger.warning("Could not fetch selection options for %s: %s", USER_ASSOC_MODEL, e)

    if new_links:
        create_vals = [
            {
                "x_user_id": user_id,
                "x_association_type": assoc_type,
                "x_link_to": ref,
                "x_active": True,
            }
            for ref in new_links
        ]
        odoo.execute_kw(USER_ASSOC_MODEL, "create", [create_vals])

    return new_links


@router.get("", response_class=HTMLResponse)
async def show_users_page(
    request: Request,
    current_user: dict = Depends(require_admin_user),
):
    """Renders the User Management list page."""
    base_ctx = get_portal_base_context(request=request, user=current_user, odoo=odoo)

    role_map = get_odoo_selection_map(PORTAL_USER_MODEL, "x_user_type")
    role_options = get_odoo_selection_options(PORTAL_USER_MODEL, "x_user_type")
    role_options = [{"value": item[0], "label": item[1]} for item in role_options]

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

    # Pre-fetch all associations to display tags in the list view
    all_associations = odoo.execute_kw(
        USER_ASSOC_MODEL,
        "search_read",
        [[("x_active", "=", True)]],
        {"fields": ["x_user_id", "x_link_to", "x_association_type"]},
    )
    assoc_by_user = {}
    for a in all_associations:
        uid_val = a["x_user_id"][0] if isinstance(a["x_user_id"], (list, tuple)) else a["x_user_id"]
        assoc_by_user.setdefault(uid_val, []).append(a["x_link_to"])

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
        user_assocs = assoc_by_user.get(u["id"], [])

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
            "associations": user_assocs,
            "associations_csv": ", ".join(user_assocs),
        })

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
    x_associations: Optional[str] = Form(None),
    current_user: dict = Depends(require_admin_user),
):
    """Creates a new user record in Odoo, adds associations, logs to chatter, and dispatches invite."""
    cleaned_email = x_email_address.strip().lower()
    cleaned_name = x_name.strip()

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

    # 1. Create user in Odoo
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

    # 2. Sync Associations
    saved_assocs = _sync_user_associations(new_user_id, x_user_type, x_associations)

    # 3. Post Chatter Log Note
    admin_name = current_user.get("x_name") or "Administrator"
    admin_email = current_user.get("x_email_address") or ""
    role_map = get_odoo_selection_map(PORTAL_USER_MODEL, "x_user_type")
    role_label = role_map.get(x_user_type, x_user_type)

    assoc_html = f"<li><strong>Scope:</strong> <code>{', '.join(saved_assocs)}</code></li>" if saved_assocs else ""
    html_text = f"""
    <div style="font-family: arial; font-size: 13px;">
        <p><strong>Portal user invited by {admin_name} ({admin_email}):</strong></p>
        <ul style="padding-left: 20px;">
            <li><strong>Role:</strong> {role_label}</li>
            {assoc_html}
        </ul>
    </div>
    """
    post_chatter_note(
        model=PORTAL_USER_MODEL,
        record_id=new_user_id,
        body_html=html_text,
    )

    # 4. Dispatch invite email
    send_magic_link(record_id=new_user_id, email=cleaned_email)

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
    x_associations: Optional[str] = Form(None),
    current_user: dict = Depends(require_admin_user),
):
    """Updates details (name, role, and associations) and logs exact diff to Chatter."""
    # 1. Read existing record
    old_data = odoo.execute_kw(
        PORTAL_USER_MODEL,
        "read",
        [[user_id]],
        {"fields": ["x_name", "x_user_type", "x_email_address"]},
    )
    if not old_data:
        raise HTTPException(status_code=404, detail="User not found.")

    old = old_data[0]
    changes = []

    cleaned_name = x_name.strip()
    cleaned_role = x_user_type.strip()

    role_map = get_odoo_selection_map(PORTAL_USER_MODEL, "x_user_type")

    if old.get("x_name") != cleaned_name:
        changes.append(f"Name changed from '<em>{old.get('x_name')}</em>' to '<strong>{cleaned_name}</strong>'")

    if old.get("x_user_type") != cleaned_role:
        old_lbl = role_map.get(old.get("x_user_type"), old.get("x_user_type"))
        new_lbl = role_map.get(cleaned_role, cleaned_role)
        changes.append(f"Role changed from <strong>{old_lbl}</strong> to <strong>{new_lbl}</strong>")

    # 2. Update user core fields
    odoo.execute_kw(
        PORTAL_USER_MODEL,
        "write",
        [[user_id], {
            "x_name": cleaned_name,
            "x_user_type": cleaned_role,
        }],
    )

    # 3. Read old associations for comparison
    old_assocs = odoo.execute_kw(
        USER_ASSOC_MODEL,
        "search_read",
        [[("x_user_id", "=", user_id)]],
        {"fields": ["x_link_to"]},
    )
    old_set = {a["x_link_to"] for a in old_assocs}

    # Sync new associations
    saved_assocs = _sync_user_associations(user_id, cleaned_role, x_associations)
    new_set = set(saved_assocs)

    if old_set != new_set:
        if new_set:
            changes.append(f"Scope associations updated to: <code>{', '.join(saved_assocs)}</code>")
        else:
            changes.append("All scope associations removed.")

    # 4. Post Chatter Note if anything changed
    if changes:
        admin_name = current_user.get("x_name") or "Administrator"
        admin_email = current_user.get("x_email_address") or ""
        html_text = f"""
        <div style="font-family: arial; font-size: 13px;">
            <p><strong>Portal user updated by {admin_name} ({admin_email}):</strong></p>
            <ul style="padding-left: 20px;">
                {''.join(f'<li>{c}</li>' for c in changes)}
            </ul>
        </div>
        """
        post_chatter_note(
            model=PORTAL_USER_MODEL,
            record_id=user_id,
            body_html=html_text,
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
        [[user_id], ["x_active", "x_name", "x_email_address"]],
        {"context": {"active_test": False}},
    )
    if not records:
        raise HTTPException(status_code=404, detail="User not found.")

    target_user = records[0]
    current_status = bool(target_user.get("x_active"))
    new_status = not current_status

    vals = {"x_active": new_status}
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
    admin_name = current_user.get("x_name") or "Administrator"
    admin_email = current_user.get("x_email_address") or ""
    user_name = target_user.get("x_name")
    user_email = target_user.get("x_email_address")

    html_text = f"""
    <div style="font-family: arial; font-size: 13px;">
        <p><strong>Portal user updated by {admin_name} ({admin_email}):</strong></p>
        <ul style="padding-left: 20px;">
            <li><strong>{user_name}</strong> ({user_email}) has been <strong>{status_str}</strong>.</li>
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
    """Permanently deletes a user record and their associations from Odoo."""
    if current_user.get("id") == user_id:
        return JSONResponse(
            status_code=400,
            content={"success": False, "message": "You cannot delete your own account."},
        )

    try:
        # 1. Clean up associations
        assoc_ids = odoo.execute_kw(
            USER_ASSOC_MODEL,
            "search",
            [[("x_user_id", "=", user_id)]],
        )
        if assoc_ids:
            odoo.execute_kw(USER_ASSOC_MODEL, "unlink", [assoc_ids])

        # 2. Delete the user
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
    records = odoo.execute_kw(
        PORTAL_USER_MODEL,
        "read",
        [[user_id], ["x_name", "x_email_address"]],
        {"context": {"active_test": False}},
    )
    if not records:
        raise HTTPException(status_code=404, detail="User not found.")

    target_user = records[0]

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

    admin_name = current_user.get("x_name") or "Administrator"
    admin_email = current_user.get("x_email_address") or ""
    user_name = target_user.get("x_name")
    user_email = target_user.get("x_email_address")

    html_text = f"""
    <div style="font-family: arial; font-size: 13px;">
        <p><strong>Portal user updated by {admin_name} ({admin_email}):</strong></p>
        <ul style="padding-left: 20px;">
            <li><strong>2FA has been reset</strong> for <strong>{user_name}</strong> ({user_email}). Fresh activation link sent.</li>
        </ul>
    </div>
    """

    post_chatter_note(
        model=PORTAL_USER_MODEL,
        record_id=user_id,
        body_html=html_text,
    )

    return JSONResponse(res)
