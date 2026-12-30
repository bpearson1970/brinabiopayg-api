# routers/portal_config.py

from collections import defaultdict
from fastapi import APIRouter, Request, Depends, HTTPException, status
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from services.odoo_client import odoo

from services.odoo_helpers import (
    load_grouped_system_params,
    get_system_parameters_def,
    get_odoo_param,
    sync_system_params_from_seed,
)

from utils.portal_deps import (
    get_portal_base_context,
    build_portal_response,
    require_portal_admin,
    PORTAL_COOKIE_NAME,
)

from core.config import (
    PORTAL_TEMPLATES_DIR,
)

router = APIRouter(prefix="/portal/config", tags=["System Configuration"])
templates = Jinja2Templates(directory=PORTAL_TEMPLATES_DIR)

@router.get("")
async def show_config_page(
    request: Request,
    saved: bool = False,
    user: dict = Depends(require_portal_admin)
):
    token = request.cookies.get(PORTAL_COOKIE_NAME)
    grouped_params, categories = load_grouped_system_params()

    context = get_portal_base_context(request=request, user=user, odoo=odoo)
    context.update({
        "banner_title": "System Settings",
        "grouped_params": grouped_params,
        "categories": categories,
        "saved": saved,
    })

    template = templates.get_template("system_config.html")
    html_content = template.render(**context)

    return build_portal_response(html_content, token)

@router.post("", response_class=HTMLResponse)
async def save_config_page(
    request: Request,
    user: dict = Depends(require_portal_admin)
):
    """
    Saves edited parameters to Odoo and re-runs the synchronization
    routine to ensure runtime consistency.
    """
    form_data = await request.form()
    param_defs = get_system_parameters_def()

    updated_count = 0
    try:
        for key, meta in param_defs.items():
            # Security guard: never update read-only parameters
            if meta.get("read_only"):
                continue

            if key in form_data:
                new_val = str(form_data[key]).strip()
                current_val = str(get_odoo_param(key, default=""))
                
                if new_val != current_val:
                    odoo.execute_kw(
                        "ir.config_parameter",
                        "set_param",
                        [key, new_val]
                    )
                    updated_count += 1

        # If any parameter was updated, trigger the update/sync routine
        if updated_count > 0:
            sync_system_params_from_seed()

    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to update Odoo parameters: {str(e)}"
        )

    return RedirectResponse(url="/portal/config?saved=true", status_code=status.HTTP_303_SEE_OTHER)
