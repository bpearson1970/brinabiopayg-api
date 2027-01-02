# routers/portal_dashboard.py

from fastapi import APIRouter, Request, Depends, HTTPException, status, Query
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from fastapi.templating import Jinja2Templates

from services.odoo_client import odoo

from services.dashboard_service import (
    load_user_dashboard,
    get_chart_def,
    fetch_pipeline_metrics,
    fetch_submissions_drilldown,
    get_user_submission_domain,
)

from utils.portal_deps import (
    get_portal_base_context,
    build_portal_response,
    get_current_portal_user,
    PORTAL_COOKIE_NAME,
    get_user_by_token,
)

from core.config import (
    PORTAL_TEMPLATES_DIR,
)

router = APIRouter(tags=["Portal Dashboard"])
templates = Jinja2Templates(directory=PORTAL_TEMPLATES_DIR)

@router.get("/portal/dashboard")
async def show_dashboard(request: Request, user: dict = Depends(get_current_portal_user)):
    token = request.cookies.get(PORTAL_COOKIE_NAME)
    dashboard_data = load_user_dashboard(odoo=odoo, user=user, client_group="all")

    # 1. Base portal context (version, session extension, branding, user flags)
    context = get_portal_base_context(request=request, user=user, odoo=odoo)

    # 2. Add page-specific variables
    context.update({
        "banner_title": dashboard_data.get("dashboard_title", "PAYG Portal Dashboard"),
        "dashboard_rows": dashboard_data.get("rows", []),
    })

    template = templates.get_template("dashboard.html")
    html_content = template.render(**context)

    return build_portal_response(html_content, token)


@router.get("/portal/auth/api/dashboard/chart-data")
@router.get("/portal/api/dashboard/chart-data", include_in_schema=False)
def get_chart_data(request: Request, chart_id: str = Query(...), period: str = Query("week")):
    """Fetches series metrics for dashboard charts."""
    token = request.cookies.get(PORTAL_COOKIE_NAME)
    user = get_user_by_token(token)
    if not user:
        return JSONResponse({"error": "Unauthorized"}, status_code=401)

    chart_def = get_chart_def(chart_id)
    if not chart_def:
        return JSONResponse({"series_data": [0, 0, 0, 0]})

    stage_cfg = chart_def.get("stage_config", {})
    metrics = fetch_pipeline_metrics(odoo, user, stage_cfg, period=period)

    cols = chart_def.get("columns", [])
    series_data = [metrics.get(c["key"], 0) for c in cols]
    return JSONResponse({"series_data": series_data})


@router.get("/portal/auth/api/dashboard/drilldown")
@router.get("/portal/api/dashboard/drilldown", include_in_schema=False)
def get_chart_drilldown(
    request: Request,
    chart_id: str = Query(...),
    column_key: str = Query(...),
    period: str = Query("week"),
):
    """Fetches submission drilldown records for clicked column."""
    token = request.cookies.get(PORTAL_COOKIE_NAME)
    user = get_user_by_token(token)
    if not user:
        return JSONResponse({"error": "Unauthorized"}, status_code=401)

    is_admin = user.get("x_user_type") == "admin"
    records = fetch_submissions_drilldown(
        odoo, user, column_key=column_key, period=period, chart_id=chart_id
    )
    return JSONResponse({"records": records, "count": len(records), "is_admin": is_admin})
