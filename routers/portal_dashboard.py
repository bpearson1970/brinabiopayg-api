# routers/portal_dashboard.py


@router.get("/dashboard", response_class=HTMLResponse)
def show_dashboard(request: Request):
    """
    Renders the authenticated PAYG Portal Dashboard with:
    - Token authentication verification
    - Anti-caching headers (prevents browser 'Back' button exposure)
    - Dynamic version info from Odoo (x_payg_version)
    """
    token = request.cookies.get(PORTAL_COOKIE_NAME)
    if not token:
        return RedirectResponse(url="/portal/auth/login", status_code=303)

    # 1. Verify user session in Odoo
    users = odoo.execute_kw(
        PORTAL_USER_MODEL,
        "search_read",
        [[("x_invite_token", "=", token), ("x_active", "=", True)]],
        {
            "fields": [
                "id",
                "x_name",
                "x_email_address",
                "x_user_type",
                "x_last_login",
                "x_invite_expires_at"
            ],
            "limit": 1
        }
    )

    if not users:
        return RedirectResponse(url="/portal/auth/login", status_code=303)

    user = users[0]

    # Validate token expiry
    if user.get("x_invite_expires_at"):
        try:
            expiry = datetime.strptime(
                user["x_invite_expires_at"], "%Y-%m-%d %H:%M:%S"
            ).replace(tzinfo=timezone.utc)
            if datetime.now(timezone.utc) > expiry:
                return RedirectResponse(url="/portal/auth/login", status_code=303)
        except Exception:
            pass

    # 2. Fetch latest version from x_payg_version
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
                "limit": 1
            }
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

    # 3. Format ISO string for last login so browser JS converts it to local machine time
    last_login_iso = ""
    if user.get("x_last_login"):
        try:
            # Assumes Odoo stores in UTC
            dt = datetime.strptime(user["x_last_login"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
            last_login_iso = dt.isoformat()
        except Exception:
            last_login_iso = user["x_last_login"]

    # After user validation passes:
    new_expiry = datetime.now(timezone.utc) + timedelta(minutes=PORTAL_SESSION_TIMEOUT_MINUTES)
    
    # Extend session in Odoo
    try:
        odoo.execute_kw(
            PORTAL_USER_MODEL,
            "write",
            [[user["id"]], {"x_invite_expires_at": new_expiry.strftime("%Y-%m-%d %H:%M:%S")}],
        )
    except Exception as e:
        print(f"[PORTAL SESSION] Warning updating session expiry: {e}", flush=True)
    
    branding = get_html_branding_context()
    template = templates.get_template("portal_dashboard.html")

    # Determine role (from Odoo x_user_type)
    user_type = user.get("x_user_type") or "internal"
    
    # Pass odoo connection and user dict to populate live counts
    dashboard_data = load_user_dashboard(odoo=odoo, user=user, client_group="all")
    
    html_content = template.render(
        request=request,
        page_title=dashboard_data.get("dashboard_title", "PAYG Portal Dashboard"),
        dashboard_rows=dashboard_data.get("rows", []),
        user_name=user.get("x_name", "Portal User"),
        last_login_iso=last_login_iso,
        app_version=app_version,
        version_date=version_date,
        timeout_minutes=PORTAL_SESSION_TIMEOUT_MINUTES,
        **branding
    )

    response = HTMLResponse(content=html_content)

    # Refresh the browser cookie expiration
    response.set_cookie(
        key=PORTAL_COOKIE_NAME,
        value=token,
        max_age=PORTAL_TIMEOUT_SECONDS,
        httponly=True,
        samesite="lax",
        secure=True,
    )
    
    # 4. Return with strict anti-caching headers so hitting 'Back' forces revalidation
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0, post-check=0, pre-check=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response

@router.get("/api/dashboard/chart-data")
def get_chart_data(request: Request, chart_id: str = Query(...), period: str = Query("week")):
    token = request.cookies.get(PORTAL_COOKIE_NAME)
    if not token:
        return JSONResponse({"error": "Unauthorized"}, status_code=401)

    # Verify user session using your existing global odoo client
    users = odoo.execute_kw(
        PORTAL_USER_MODEL,
        "search_read",
        [[("x_invite_token", "=", token), ("x_active", "=", True)]],
        {
            "fields": ["id", "x_name", "x_email_address", "x_user_type"],
            "limit": 1,
        },
    )

    if not users:
        return JSONResponse({"error": "Unauthorized"}, status_code=401)

    user = users[0]

    chart_def = get_chart_def(chart_id)
    if not chart_def:
        return JSONResponse({"series_data": [0, 0, 0, 0]})

    stage_cfg = chart_def.get("stage_config", {})
    metrics = fetch_pipeline_metrics(odoo, user, stage_cfg, period=period)

    # Preserve the order of columns defined in the JSON
    cols = chart_def.get("columns", [])
    series_data = [metrics.get(c["key"], 0) for c in cols]
    return JSONResponse({"series_data": series_data})


@router.get("/api/dashboard/drilldown")
def get_chart_drilldown(request: Request, chart_id: str = Query(...), column_key: str = Query(...), period: str = Query("week")):
    token = request.cookies.get(PORTAL_COOKIE_NAME)
    if not token:
        return JSONResponse({"error": "Unauthorized"}, status_code=401)

    users = odoo.execute_kw(
        PORTAL_USER_MODEL,
        "search_read",
        [[("x_invite_token", "=", token), ("x_active", "=", True)]],
        {
            "fields": ["id", "x_name", "x_email_address", "x_user_type"],
            "limit": 1,
        },
    )

    if not users:
        return JSONResponse({"error": "Unauthorized"}, status_code=401)

    user = users[0]
    is_admin = user.get("x_user_type") == "admin"
    
    records = fetch_submissions_drilldown(odoo, user, column_key=column_key, period=period, chart_id=chart_id)
    return JSONResponse({"records": records, "count": len(records), "is_admin": is_admin})
