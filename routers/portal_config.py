# routers/portal_config.py

from collections import defaultdict
from fastapi import APIRouter, Request, Depends, HTTPException, status
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from services.odoo_client import odoo
from services.odoo_helpers import get_odoo_param, get_system_parameters_def
from utils.doc_helpers import get_html_branding_context
from utils.portal_deps import require_portal_admin

from core.config import (
    PORTAL_TEMPLATES_DIR,
)

router = APIRouter(prefix="/portal/config", tags=["System Configuration"])
templates = Jinja2Templates(directory="PORTAL_TEMPLATES_DIR")

CATEGORY_ORDER = [
    "Portal Settings",
    "PAYG Submission Notification",
    "PAYG Submission Daily Digest",
    "DEV / PROD Mapping Files",
    "Other Settings"
]

@router.get("", response_class=HTMLResponse)
async def show_config_page(
    request: Request,
    user: dict = Depends(require_portal_admin),
    saved: bool = False
):
    param_defs = get_system_parameters_def()
    branding = get_html_branding_context()

    grouped_params = defaultdict(list)
    for key, meta in param_defs.items():
        live_val = get_odoo_param(key, default=meta["value"])
        grouped_params[meta["category"]].append({
            "key": key,
            "description": meta["description"],
            "value": live_val,
            "category_sort": meta["category_sort"],
            "read_only": meta.get("read_only", False)
        })

    # Sort parameters within each category
    for cat in grouped_params:
        grouped_params[cat].sort(key=lambda x: x["category_sort"])

    # Sort categories according to custom display order
    sorted_categories = sorted(
        grouped_params.keys(),
        key=lambda c: CATEGORY_ORDER.index(c) if c in CATEGORY_ORDER else 999
    )

    template = templates.get_template("portal_system_config.html")
    return template.render(
        request=request,
        user=user,
        categories=sorted_categories,
        grouped_params=grouped_params,
        saved=saved,
        **branding
    )

@router.post("", response_class=HTMLResponse)
async def save_config_page(
    request: Request,
    user: dict = Depends(require_portal_admin)
):
    """Saves editable parameters to Odoo, skipping any read_only keys."""
    form_data = await request.form()
    param_defs = get_system_parameters_def()

    try:
        for key, meta in param_defs.items():
            # Security check: never update read-only parameters
            if meta.get("read_only"):
                continue

            if key in form_data:
                val = str(form_data[key]).strip()
                odoo.execute_kw(
                    "ir.config_parameter",
                    "set_param",
                    [key, val]
                )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to update Odoo parameters: {str(e)}"
        )

    return RedirectResponse(url="/portal/config?saved=true", status_code=status.HTTP_303_SEE_OTHER)
