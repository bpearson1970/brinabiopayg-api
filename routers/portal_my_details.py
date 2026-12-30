# routers/portal_my_details.py

import logging
from fastapi import APIRouter, Request, Depends, HTTPException, status
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, constr

from utils.portal_deps import require_portal_user, PORTAL_USER_MODEL
from services.odoo_helpers import get_odoo_client, get_odoo_param

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/portal/my-details", tags=["Portal My Details"])


class UpdateNamePayload(BaseModel):
    x_name: constr(strip_whitespace=True, min_length=1, max_length=120)


@router.get("", response_class=HTMLResponse)
async def show_my_details_page(
    request: Request,
    current_user: dict = Depends(require_portal_user)
):
    """
    Renders the 'My Details' page with the logged-in user's information.
    """
    templates = request.app.state.templates
    odoo = get_odoo_client()
    user_id = current_user.get("id")

    if not user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User session invalid."
        )

    # Read the 4 required fields directly from Odoo using PORTAL_USER_MODEL
    fields_to_read = ["x_name", "x_email_address", "x_user_type", "x_last_login"]
    records = odoo.execute_kw(
        PORTAL_USER_MODEL,
        "read",
        [[user_id], fields_to_read]
    )

    if not records:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Portal user record not found in Odoo."
        )

    profile_data = records[0]

    # Clean up empty/False values for display
    profile = {
        "x_name": profile_data.get("x_name") or "",
        "x_email_address": profile_data.get("x_email_address") or "",
        "x_user_type": profile_data.get("x_user_type") or "Standard User",
        "x_last_login": profile_data.get("x_last_login") or "",
    }

    # Derive standard context passed to base.html
    user_type_code = "admin" if profile["x_user_type"].lower() == "administrator" else "user"

    return templates.TemplateResponse(
        "my_details.html",  # Flat template path (no 'portal/' prefix)
        {
            "request": request,
            "page_title": "My Details",
            "banner_title": get_odoo_param("payg.portal_banner_title", "PAYG Portal Dashboard"),
            "header_logo": get_odoo_param("payg.portal_header_logo", ""),
            "footer_logo": get_odoo_param("payg.portal_footer_logo", ""),
            "app_version": get_odoo_param("payg.portal_app_version", "1.0.0"),
            "version_date": get_odoo_param("payg.portal_version_date", ""),
            "timeout_minutes": int(get_odoo_param("payg.portal_session_timeout", 60)),
            "user_name": profile["x_name"],
            "user_type": user_type_code,
            "last_login_iso": profile["x_last_login"],
            "profile": profile,
            "active_page": "my_details",
        }
    )


@router.post("", response_class=JSONResponse)
async def update_my_name(
    payload: UpdateNamePayload,
    current_user: dict = Depends(require_portal_user)
):
    """
    Updates only x_name for the logged-in user in Odoo.
    """
    user_id = current_user.get("id")
    if not user_id:
        return JSONResponse(
            status_code=status.HTTP_401_UNAUTHORIZED,
            content={"status": "error", "message": "User session invalid."}
        )

    odoo = get_odoo_client()
    new_name = payload.x_name

    try:
        # Write only the x_name field to Odoo
        odoo.execute_kw(
            PORTAL_USER_MODEL,
            "write",
            [[user_id], {"x_name": new_name}]
        )

        logger.info(f"[PORTAL USER] User {user_id} updated name to '{new_name}'")

        return JSONResponse(content={
            "status": "success",
            "updated_name": new_name
        })

    except Exception as e:
        logger.error(f"[PORTAL USER ERROR] Failed to update user {user_id}: {e}", exc_info=True)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"status": "error", "message": str(e), "detail": str(e)}
        )
