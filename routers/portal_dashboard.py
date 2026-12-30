# routers/portal_dashboard.py

from datetime import datetime, timezone, timedelta
from fastapi import APIRouter, Request, Query
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from fastapi.templating import Jinja2Templates

from services.odoo_client import odoo
from utils.doc_helpers import get_html_branding_context
from services.dashboard_service import (
    load_user_dashboard,
    get_chart_def,
    fetch_pipeline_metrics,
    fetch_submissions_drilldown,
)

from utils.portal_deps import (
    PORTAL_COOKIE_NAME,
    PORTAL_USER_MODEL,
    VERSION_MODEL,
    PORTAL_SESSION_TIMEOUT_MINUTES,
    PORTAL_TIMEOUT_SECONDS,
    get_user_by_token,
    PORTAL_PAGE_TITLE,
)

from core.config import (
    PORTAL_TEMPLATES_DIR,
)

router = APIRouter(tags=["Portal Dashboard"])
templates = Jinja2Templates(directory=PORTAL_TEMPLATES_DIR)


@router.get("/portal/dashboard", response_class=HTMLResponse)
@router.get("/portal/auth/dashboard", response_class=HTMLResponse, include_in_schema=False)
def show_dashboard(request: Request):
    """
    Renders the authenticated PAYG Portal Dashboard:
    - Verifies token session in Odoo
    - Anti-caching headers
    - Dynamic version info from Odoo (x_payg_version)
    - Extends session cookie and Odoo invite expiry
    """
    token = request.cookies.get(PORTAL_COOKIE_NAME)
    user = get_user_by_token(token)
    if not user:
        return RedirectResponse(url="/portal/auth/login", status_code=303)

    # 1. Fetch latest version from x_payg_version
    app_version = "Version 1.0.0"
    version_date = "December 2026"
    try:
        versions = odoo.execute_kw(
            VERSION_MODEL,
            "search_read",
            [[]],
            {
                "fields": ["x_name", "x_release_date"],
                "order": "create_date desc",
                "limit": 1,
            },
        )
        if versions:
            latest = versions[0]
            if latest.get("x_name"):
                app_version = latest["x_name"]
            if latest.get("x_release_date"):
                try:
                    rel_dt = datetime.strptime(str(latest["x_release_date"]), "%Y-%m-%d")
                    version_date = f"{rel_dt.day} {rel_dt.strftime('%B %Y')}"
                except Exception:
                    version_date = str(latest["x_release_date"])
    except Exception as e:
        print(f"[PORTAL DASHBOARD] Note: Could not fetch version from {VERSION_MODEL}: {e}", flush=True)

    # 2. Format ISO string for client-side local time rendering
    last_login_iso = ""
    if user.get("x_last_login"):
        try:
            dt = datetime.strptime(user["x_last_login"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
            last_login_iso = dt.isoformat()
        except Exception:
            last_login_iso = user["x_last_login"]

    # 3. Extend session in Odoo
    new_expiry = datetime.now(timezone.utc) + timedelta(minutes=PORTAL_SESSION_TIMEOUT_MINUTES)
    try:
        odoo.execute_kw(
            PORTAL_USER_MODEL,
            "write",
            [[user["id"]], {"x_invite_expires_at": new_expiry.strftime("%Y-%m-%d %H:%M:%S")}],
        )
    except Exception as e:
        print(f"[PORTAL SESSION] Warning updating session expiry: {e}", flush=True)

    branding = get_html_branding_context()
    template = templates.get_template("dashboard.html")
    dashboard_data = load_user_dashboard(odoo=odoo, user=user, client_group="all")

    user_type = user.get("x_user_type")

    html_content = template.render(
        request=request,
        banner_title=dashboard_data.get("dashboard_title", "PAYG Portal Dashboard"),
        page_title=PORTAL_PAGE_TITLE,
        dashboard_rows=dashboard_data.get("rows", []),
        user_name=user.get("x_name", "Portal User"),
        user=user,
        user_type=user_type,
        last_login_iso=last_login_iso,
        app_version=app_version,
        version_date=version_date,
        timeout_minutes=PORTAL_SESSION_TIMEOUT_MINUTES,
        **branding,
    )

    response = HTMLResponse(content=html_content)
    response.set_cookie(
        key=PORTAL_COOKIE_NAME,
        value=token,
        max_age=PORTAL_TIMEOUT_SECONDS,
        httponly=True,
        samesite="lax",
        secure=True,
    )
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0, post-check=0, pre-check=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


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
