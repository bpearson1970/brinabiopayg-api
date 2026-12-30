# routers/portal_my_details.py

import logging
from fastapi import APIRouter, Request, Depends, HTTPException, status
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, constr

from utils.portal_deps import (
    get_user_by_token,
    get_portal_base_context,
    PORTAL_USER_MODEL
)
from services.odoo_helpers import get_odoo_client

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/portal/my-details", tags=["Portal My Details"])

USER_TYPE_LABELS = {
    "admin": "Administrator",
    "internal": "Internal User",
    "client": "Client",
    "client_group": "Client Group",
    "broker": "Broker"
}


class UpdateNamePayload(BaseModel):
    x_name: constr(strip_whitespace=True, min_length=1, max_length=120)


@router.get("", response_class=HTMLResponse)
async def show_my_details_page(
    request: Request,
    current_user: dict = Depends(get_user_by_token)
):
    """
    Renders the 'My Details' page using the authenticated session from get_user_by_token
    and the centralized get_portal_base_context.
    """
    templates = request.app.state.templates
    odoo = get_odoo_client()
    user_id = current_user.get("id")

    if not user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User session invalid."
        )

    # Read the 4 required fields from Odoo
    fields = ["x_name", "x_email_address", "x_user_type", "x_last_login"]
    records = odoo.execute_kw(
        PORTAL_USER_MODEL,
        "read",
        [[user_id], fields]
    )

    if not records:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Portal user record not found in Odoo."
        )

    record = records[0]
    raw_user_type = record.get("x_user_type") or ""

    profile = {
        "x_name": record.get("x_name") or "",
        "x_email_address": record.get("x_email_address") or "",
        "x_user_type": USER_TYPE_LABELS.get(raw_user_type, raw_user_type or "Unknown"),
        "x_last_login": record.get("x_last_login") or "",
    }

    # Centralized base context provides logos, banner title, version, timeout, user details
    context = get_portal_base_context(request, current_user)
    context.update({
        "page_title": "My Details",
        "profile": profile,
        "active_page": "my_details",
    })

    return templates.TemplateResponse("my_details.html", context)


@router.post("", response_class=JSONResponse)
async def update_my_name(
    payload: UpdateNamePayload,
    current_user: dict = Depends(get_user_by_token)
):
    """
    Updates x_name for the logged-in user identified by their session token.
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
