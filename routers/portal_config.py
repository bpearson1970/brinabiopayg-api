# routers/portal_config.py

from fastapi import APIRouter, Request, Form, Depends, HTTPException, status
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from services.odoo_client import odoo
from services.odoo_helpers import get_odoo_param
from utils.doc_helpers import get_html_branding_context
from utils.portal_deps import require_portal_admin

router = APIRouter(prefix="/portal/config", tags=["System Configuration"])
templates = Jinja2Templates(directory="templates")

CONFIG_KEYS = {
    "token_expiry": "payg.portal_token_expiry_hours",
    "session_timeout": "payg.portal_session_timeout_minutes",
    "totp_issuer": "payg.portal_totp_issuer",
    "cookie_name": "payg.portal_cookie_name",
    "version_model": "payg.version_model",
    "user_model": "payg.portal_user_model",
}


def set_odoo_param(key: str, value: str):
    """Creates or updates an ir.config_parameter record in Odoo."""
    odoo.execute_kw(
        "ir.config_parameter",
        "set_param",
        [key, str(value)],
    )


@router.get("", response_class=HTMLResponse)
async def show_config_page(
    request: Request,
    user: dict = Depends(require_portal_admin),
    saved: bool = False,
):
    """Renders the System Configuration page for Administrators."""
    branding = get_html_branding_context()

    current_config = {
        "token_expiry": get_odoo_param(CONFIG_KEYS["token_expiry"], default="12"),
        "session_timeout": get_odoo_param(CONFIG_KEYS["session_timeout"], default="30"),
        "totp_issuer": get_odoo_param(CONFIG_KEYS["totp_issuer"], default="not set"),
        "cookie_name": get_odoo_param(CONFIG_KEYS["cookie_name"], default="payg_portal_session"),
        "version_model": get_odoo_param(CONFIG_KEYS["version_model"], default="x_payg_version"),
        "user_model": get_odoo_param(CONFIG_KEYS["user_model"], default="x_payg_portal_users"),
    }

    template = templates.get_template("portal_system_config.html")
    return template.render(
        request=request,
        user=user,
        config=current_config,
        saved=saved,
        **branding,
    )


@router.post("", response_class=HTMLResponse)
async def save_config_page(
    request: Request,
    user: dict = Depends(require_portal_admin),
    token_expiry: str = Form(...),
    session_timeout: str = Form(...),
    totp_issuer: str = Form(...),
    cookie_name: str = Form(...),
    version_model: str = Form(...),
    user_model: str = Form(...),
):
    """Persists updated parameters back to Odoo ir.config_parameter."""
    try:
        set_odoo_param(CONFIG_KEYS["token_expiry"], token_expiry.strip())
        set_odoo_param(CONFIG_KEYS["session_timeout"], session_timeout.strip())
        set_odoo_param(CONFIG_KEYS["totp_issuer"], totp_issuer.strip())
        set_odoo_param(CONFIG_KEYS["cookie_name"], cookie_name.strip())
        set_odoo_param(CONFIG_KEYS["version_model"], version_model.strip())
        set_odoo_param(CONFIG_KEYS["user_model"], user_model.strip())
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to update Odoo parameters: {str(e)}",
        )

    return RedirectResponse(url="/portal/config?saved=true", status_code=status.HTTP_303_SEE_OTHER)
