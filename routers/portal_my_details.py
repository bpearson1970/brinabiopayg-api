# routers/portal_my_details.py

import logging
from fastapi import APIRouter, Request, Depends, HTTPException, status
from fastapi.responses import JSONResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, constr

from services.odoo_client import odoo
from utils.portal_deps import (
    get_portal_base_context,
    build_portal_response,
    get_current_portal_user,
    PORTAL_COOKIE_NAME,
    PORTAL_USER_MODEL,
)
from core.config import PORTAL_TEMPLATES_DIR

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Portal My Details"])
templates = Jinja2Templates(directory=PORTAL_TEMPLATES_DIR)

USER_TYPE_LABELS = {
    "admin": "Administrator",
    "internal": "Internal User",
    "client": "Client",
    "client_group": "Client Group",
    "broker": "Broker",
}


class UpdateNamePayload(BaseModel):
    x_name: constr(strip_whitespace=True, min_length=1, max_length=120)


@router.get("/portal/my-details")
async def show_my_details_page(
    request: Request, 
    user: dict = Depends(get_current_portal_user)
):
    """
    Renders the 'My Details' page with the authenticated user's information.
    """
    token = request.cookies.get(PORTAL_COOKIE_NAME)
    user_id = user.get("id")

    # Fetch fresh user details from Odoo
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

    # 1. Base portal context (branding, logos, version, session expiry refresh)
    context = get_portal_base_context(request=request, user=user, odoo=odoo)

    # 2. Add page-specific variables
    context.update({
        "page_title": "My Details",
        "banner_title": "My Details",
        "profile": profile,
        "active_page": "my_details",
    })

    template = templates.get_template("my_details.html")
    html_content = template.render(**context)

    return build_portal_response(html_content, token)


@router.post("/portal/my-details")
async def update_my_name(
    payload: UpdateNamePayload,
    user: dict = Depends(get_current_portal_user)
):
    """
    Updates x_name for the logged-in user in Odoo.
    """
    user_id = user.get("id")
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
