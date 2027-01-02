import json
from pathlib import Path
from datetime import datetime, timedelta, timezone

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"


def get_period_start_date(period: str):
    """Returns the starting UTC datetime string for the chosen period, or None for inception."""
    now = datetime.now(timezone.utc)
    if period == "day":
        return (now - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
    elif period == "week":
        return (now - timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S")
    elif period == "month":
        return (now - timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S")
    return None  # Inception = no lower date boundary


def get_chart_def(chart_id: str) -> dict:
    """Helper to load a chart definition from dashboard_charts.json."""
    charts_file = CONFIG_DIR / "dashboard_charts.json"
    if charts_file.exists():
        with open(charts_file, "r", encoding="utf-8") as f:
            catalog = json.load(f).get("charts", {})
            return catalog.get(chart_id, {})
    return {}


def get_selection_label_map(odoo, model: str, field_name: str) -> dict:
    """Fetches technical key -> human readable label mapping for an Odoo Selection field."""
    try:
        res = odoo.execute_kw(
            model,
            "fields_get",
            [[field_name]],
            {"attributes": ["selection"]}
        )
        selection_list = res.get(field_name, {}).get("selection", [])
        return {item[0]: item[1] for item in selection_list}
    except Exception as e:
        print(f"[SELECTION LOOKUP] Could not fetch selection for {model}.{field_name}: {e}", flush=True)
        return {}


def get_user_submission_domain(odoo, portal_user: dict, target_model: str = "x_payg_onboarding") -> list:
    """
    Builds the Odoo search domain for onboarding records based on user role and associations.
    """
    user_type = (portal_user.get("x_user_type") or "").strip().lower()
    user_id = portal_user.get("id")

    # 1. Admin & Internal see everything
    if user_type in ["admin", "internal", "administrator", "internal user", "internal_user"]:
        return []

    # 2. Fetch associations without assuming x_active exists
    try:
        assoc_records = odoo.execute_kw(
            "x_payg_user_associatio",
            "search_read",
            [[("x_user_id", "=", user_id)]],
            {"fields": ["x_association_type", "x_link_to"]},
        )
    except Exception as e:
        print(f"[ASSOCIATION DOMAIN ERROR] Failed to query x_payg_user_associatio: {e}", flush=True)
        return [("id", "=", False)]

    if not assoc_records:
        print(f"[ASSOCIATION DOMAIN] No association records found for user_id={user_id}", flush=True)
        return [("id", "=", False)]

    # Prefix for log queries
    prefix = "x_onboarding_id." if target_model == "x_payg_onboarding_log" else ""

    # 3. Check for PAYG Client (specific submission)
    if "client" in user_type and "group" not in user_type:
        submission_refs = [
            str(r["x_link_to"]).strip()
            for r in assoc_records
            if str(r.get("x_association_type", "")).lower().replace(" ", "_") in ["submission_id", "submission"]
            and r.get("x_link_to")
        ]
        if not submission_refs:
            return [("id", "=", False)]
        return [(f"{prefix}x_name", "in", submission_refs)]

    # 4. Broker / Client Group (Form IDs)
    else:
        raw_form_ids = [
            str(r["x_link_to"]).strip()
            for r in assoc_records
            if str(r.get("x_association_type", "")).lower().replace(" ", "_") in ["form_id", "form"]
            and r.get("x_link_to")
        ]

        if not raw_form_ids:
            print(f"[ASSOCIATION DOMAIN] No form_id associations matched in: {assoc_records}", flush=True)
            return [("id", "=", False)]

        # Include both string and integer formats to guarantee matching Odoo's field type
        form_id_values = []
        for fid in raw_form_ids:
            form_id_values.append(fid)
            if fid.isdigit():
                form_id_values.append(int(fid))

        print(f"[ASSOCIATION DOMAIN] Scoping {target_model} with form IDs: {form_id_values}", flush=True)
        return [(f"{prefix}x_form_id", "in", form_id_values)]



def fetch_pipeline_metrics(odoo, user: dict, stage_cfg: dict, period: str = "week") -> dict:
    """Generic query for any pipeline chart based on stage_config scoped to user associations."""
    start_date = get_period_start_date(period)
    
    # Base user restriction domains
    user_log_domain = get_user_submission_domain(odoo, user, target_model="x_payg_onboarding_log")
    user_onboarding_domain = get_user_submission_domain(odoo, user, target_model="x_payg_onboarding")

    log_domain = user_log_domain + ([("create_date", ">=", start_date)] if start_date else [])

    try:
        received = odoo.execute_kw(
            "x_payg_onboarding_log", "search_count",
            [log_domain + [("x_stage_id.x_order", "=", stage_cfg.get("received_order", 10))]]
        )
        in_queue = odoo.execute_kw(
            "x_payg_onboarding", "search_count",
            [user_onboarding_domain + [
                ("x_stage_id.x_order", ">=", stage_cfg.get("in_queue_min", 10)),
                ("x_stage_id.x_order", "<", stage_cfg.get("in_queue_max", 40))
            ]]
        )
        processed = odoo.execute_kw(
            "x_payg_onboarding_log", "search_count",
            [log_domain + [("x_stage_id.x_order", "=", stage_cfg.get("processed_order", 40))]]
        )
        cancelled = odoo.execute_kw(
            "x_payg_onboarding_log", "search_count",
            [log_domain + [("x_stage_id.x_order", "=", stage_cfg.get("cancelled_order", 300))]]
        )

        return {
            "received": received,
            "in_queue": in_queue,
            "processed": processed,
            "cancelled": cancelled,
        }
    except Exception as e:
        print(f"[DASHBOARD METRICS] Error: {e}", flush=True)
        return {"received": 0, "in_queue": 0, "processed": 0, "cancelled": 0}


def fetch_submissions_metrics(odoo, user: dict, period: str = "week") -> dict:
    chart_def = get_chart_def("submissions_pipeline")
    cfg = chart_def.get("stage_config", {
        "received_order": 10, "in_queue_min": 10, "in_queue_max": 40, "processed_order": 40, "cancelled_order": 300
    })
    return fetch_pipeline_metrics(odoo, user, cfg, period=period)


def load_user_dashboard(odoo, user: dict, client_group: str = "all") -> dict:
    user_type = user.get("x_user_type") or "client"

    charts_file = CONFIG_DIR / "dashboard_charts.json"
    user_file = CONFIG_DIR / "dashboard_user.json"

    charts_catalog = {}
    user_config = {}

    if charts_file.exists():
        with open(charts_file, "r", encoding="utf-8") as f:
            charts_catalog = json.load(f).get("charts", {})

    if user_file.exists():
        with open(user_file, "r", encoding="utf-8") as f:
            user_config = json.load(f).get("roles", {})

    role_data = user_config.get(user_type, user_config.get("client", {}))
    if user_type == "client":
        groups = role_data.get("groups", {})
        role_data = groups.get(client_group, groups.get("all", {}))

    dashboard_title = role_data.get("dashboard_title", "PAYG Portal Dashboard")

    resolved_rows = []
    for row in role_data.get("rows", []):
        row_charts = []
        for chart_id in row.get("charts", []):
            if chart_id not in charts_catalog:
                continue

            chart_def = charts_catalog[chart_id]
            cols = chart_def.get("columns", [])
            stage_cfg = chart_def.get("stage_config", {})

            # Scoped fetch
            metrics_data = fetch_pipeline_metrics(odoo, user, stage_cfg, period="week")

            categories = [c["label"] for c in cols]
            colors = [c["color"] for c in cols]
            data_points = [metrics_data.get(c["key"], 0) for c in cols]

            row_charts.append({
                "id": chart_def["id"],
                "type": chart_def.get("type", "column_chart"),
                "title": chart_def.get("title", ""),
                "subtitle": chart_def.get("subtitle", ""),
                "categories": categories,
                "colors": colors,
                "series_data": data_points
            })

        resolved_rows.append({
            "row_id": row.get("row_id"),
            "columns": row.get("columns", 3),
            "charts": row_charts
        })

    return {
        "dashboard_title": dashboard_title,
        "rows": resolved_rows
    }


def fetch_submissions_drilldown(odoo, user: dict, column_key: str, period: str = "week", chart_id: str = "submissions_pipeline") -> list[dict]:
    """
    Generic drilldown record query:
      - Applies user scope domain
      - Resolves records from x_payg_onboarding.
      - Returns records sorted by stage order (x_order) ASC, then submission reference ASC.
    """
    chart_def = get_chart_def(chart_id)
    stage_cfg = chart_def.get("stage_config", {
        "received_order": 10, "in_queue_min": 10, "in_queue_max": 40, "processed_order": 40, "cancelled_order": 300
    })

    start_date = get_period_start_date(period)
    awaiting_on_labels = get_selection_label_map(odoo, "x_payg_onboarding_stages", "x_awaiting_on")

    user_onboarding_domain = get_user_submission_domain(odoo, user, target_model="x_payg_onboarding")

    if column_key == "in_queue":
        onboarding_domain = user_onboarding_domain + [
            ("x_stage_id.x_order", ">=", stage_cfg.get("in_queue_min", 10)),
            ("x_stage_id.x_order", "<", stage_cfg.get("in_queue_max", 40))
        ]
    else:
        target_order = stage_cfg.get(f"{column_key}_order")
        if not target_order:
            return []

        user_log_domain = get_user_submission_domain(odoo, user, target_model="x_payg_onboarding_log")
        log_domain = user_log_domain + [("x_stage_id.x_order", "=", target_order)]
        if start_date:
            log_domain.append(("create_date", ">=", start_date))

        try:
            logs = odoo.execute_kw(
                "x_payg_onboarding_log",
                "search_read",
                [log_domain],
                {
                    "fields": ["x_onboarding_id", "write_date"],
                    "order": "write_date desc",
                    "limit": 100
                }
            )

            target_onboarding_ids = []
            for l in logs:
                val = l.get("x_onboarding_id")
                if val and isinstance(val, (list, tuple)):
                    target_onboarding_ids.append(val[0])
                elif isinstance(val, int):
                    target_onboarding_ids.append(val)

            target_onboarding_ids = list(dict.fromkeys(target_onboarding_ids))
            if not target_onboarding_ids:
                return []

            onboarding_domain = [("id", "in", target_onboarding_ids)]
        except Exception as e:
            print(f"[DRILLDOWN LOG QUERY] Error: {e}", flush=True)
            return []

    try:
        records = odoo.execute_kw(
            "x_payg_onboarding",
            "search_read",
            [onboarding_domain],
            {
                "fields": ["id", "x_name", "x_company_name", "x_stage_id", "create_date", "write_date"],
                "limit": 100
            }
        )

        stage_ids = list({r["x_stage_id"][0] for r in records if r.get("x_stage_id") and isinstance(r["x_stage_id"], (list, tuple))})
        stage_awaiting_map = {}
        stage_order_map = {}

        if stage_ids:
            try:
                stages = odoo.execute_kw(
                    "x_payg_onboarding_stages",
                    "read",
                    [stage_ids],
                    {"fields": ["id", "x_awaiting_on", "x_order"]}
                )
                for s in stages:
                    raw_val = s.get("x_awaiting_on") or ""
                    friendly = awaiting_on_labels.get(raw_val, raw_val.replace("_", " ").title() if raw_val else "-")
                    stage_awaiting_map[s["id"]] = friendly
                    stage_order_map[s["id"]] = s.get("x_order") or 0
            except Exception as se:
                print(f"[DRILLDOWN] Stage read warning: {se}", flush=True)

        formatted = []
        for r in records:
            stage_display = "-"
            stage_awaiting = "-"
            stage_order = 0
            if r.get("x_stage_id") and isinstance(r["x_stage_id"], (list, tuple)):
                stage_id = r["x_stage_id"][0]
                stage_display = r["x_stage_id"][1]
                stage_awaiting = stage_awaiting_map.get(stage_id, "-")
                stage_order = stage_order_map.get(stage_id, 0)

            formatted.append({
                "id": r.get("id"),
                "submission_ref": r.get("x_name") or "-",
                "company_name": r.get("x_company_name") or "-",
                "processing_stage": stage_display,
                "awaiting_on": stage_awaiting,
                "created_on": (r.get("create_date") or "-")[:16],
                "last_update": (r.get("write_date") or "-")[:16],
                "_stage_order": stage_order
            })

        formatted.sort(key=lambda x: (x["_stage_order"], x["submission_ref"]))

        for row in formatted:
            row.pop("_stage_order", None)

        return formatted

    except Exception as e:
        print(f"[DRILLDOWN] Error reading x_payg_onboarding: {e}", flush=True)
        return []
