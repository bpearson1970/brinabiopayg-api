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


def fetch_submissions_metrics(odoo, user: dict, period: str = "week") -> dict:
    start_date = get_period_start_date(period)
    
    """
    Fetches live metrics keyed to the column definitions:
      - received:  x_payg_onboarding_log (x_order = 10)
      - in_queue:  x_payg_onboarding snapshot (x_order >= 10 and < 40)
      - processed: x_payg_onboarding_log (x_order = 40)
      - cancelled: x_payg_onboarding_log (x_order = 300)
    """

    # Base filter for the event log
    log_domain = []
    if start_date:
        # Assuming the log timestamp field is create_date
        log_domain.append(("create_date", ">=", start_date))

    queue_domain = []

    try:
        received = odoo.execute_kw(
            "x_payg_onboarding_log", "search_count",
            [log_domain + [("x_stage_id.x_order", "=", 10)]]
        )
        # In Queue is the live snapshot as-at right now
        in_queue = odoo.execute_kw(
            "x_payg_onboarding", "search_count",
            [queue_domain + [("x_stage_id.x_order", ">=", 10), ("x_stage_id.x_order", "<", 40)]]
        )
        processed = odoo.execute_kw(
            "x_payg_onboarding_log", "search_count",
            [log_domain + [("x_stage_id.x_order", "=", 40)]]
        )
        cancelled = odoo.execute_kw(
            "x_payg_onboarding_log", "search_count",
            [log_domain + [("x_stage_id.x_order", "=", 300)]]
        )

        return {
            "received": received,
            "in_queue": in_queue,
            "processed": processed,
            "cancelled": cancelled,
        }
    except Exception as e:
        print(f"[DASHBOARD] Error fetching submissions: {e}", flush=True)
        return {"received": 0, "in_queue": 0, "processed": 0, "cancelled": 0}


def load_user_dashboard(odoo, user: dict, client_group: str = "all") -> dict:
    user_type = user.get("x_user_type") or "client"

    # Default initial view to "week"
    submissions_data = fetch_submissions_metrics(odoo, user, period="week")
    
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
    
    # 1. Fetch live metrics map
    submissions_data = fetch_submissions_metrics(odoo, user)

    resolved_rows = []
    for row in role_data.get("rows", []):
        row_charts = []
        for chart_id in row.get("charts", []):
            if chart_id not in charts_catalog:
                continue

            chart_def = charts_catalog[chart_id]
            cols = chart_def.get("columns", [])

            # Extract variable labels and colors from the column definitions
            categories = [c["label"] for c in cols]
            colors = [c["color"] for c in cols]

            # Populate data values dynamically
            if chart_id == "submissions_pipeline":
                data_points = [submissions_data.get(c["key"], 0) for c in cols]
            else:
                data_points = [0] * len(cols)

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

def get_selection_label_map(odoo, model: str, field_name: str) -> dict:
    """Fetches the technical key -> human readable label mapping for an Odoo Selection field."""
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


def fetch_submissions_drilldown(odoo, user: dict, column_key: str, period: str = "week") -> list[dict]:
    start_date = get_period_start_date(period)
    log_domain = []
    if start_date:
        log_domain.append(("create_date", ">=", start_date))

    # Fetch human-readable labels for the selection field
    awaiting_on_labels = get_selection_label_map(odoo, "x_payg_onboarding_stages", "x_awaiting_on")

    if column_key == "in_queue":
        model = "x_payg_onboarding"
        domain = [("x_stage_id.x_order", ">=", 10), ("x_stage_id.x_order", "<", 40)]
        fields_to_read = ["id", "x_name", "x_company_name", "x_stage_id", "create_date", "write_date"]
    else:
        model = "x_payg_onboarding_log"
        domain = log_domain
        if column_key == "received":
            domain += [("x_stage_id.x_order", "=", 10)]
        elif column_key == "processed":
            domain += [("x_stage_id.x_order", "=", 40)]
        elif column_key == "cancelled":
            domain += [("x_stage_id.x_order", "=", 300)]
        else:
            return []

        # Read available fields on the log model (including onboarding link if present)
        fields_to_read = ["id", "x_name", "x_stage_id", "create_date", "write_date"]

    try:
        records = odoo.execute_kw(
            model,
            "search_read",
            [domain],
            {
                "fields": fields_to_read,
                "order": "write_date desc",
                "limit": 100
            }
        )

        # Collect stage IDs to resolve stage awaiting_on
        stage_ids = list({
            r["x_stage_id"][0] 
            for r in records 
            if r.get("x_stage_id") and isinstance(r["x_stage_id"], (list, tuple))
        })
        stage_awaiting_map = {}

        if stage_ids:
            try:
                stages = odoo.execute_kw(
                    "x_payg_onboarding_stages",
                    "read",
                    [stage_ids],
                    {"fields": ["id", "x_awaiting_on"]}
                )
                for s in stages:
                    raw_val = s.get("x_awaiting_on") or ""
                    # Translate technical key to readable label (e.g. 'client' -> 'Client')
                    friendly_label = awaiting_on_labels.get(raw_val, raw_val.replace("_", " ").title() if raw_val else "-")
                    stage_awaiting_map[s["id"]] = friendly_label
            except Exception as se:
                print(f"[DRILLDOWN] Stage awaiting read warning: {se}", flush=True)

        formatted = []
        for r in records:
            stage_display = "-"
            stage_awaiting = "-"
            if r.get("x_stage_id") and isinstance(r["x_stage_id"], (list, tuple)):
                stage_id = r["x_stage_id"][0]
                stage_display = r["x_stage_id"][1]
                stage_awaiting = stage_awaiting_map.get(stage_id, "-")

            formatted.append({
                "submission_ref": r.get("x_name") or "-",
                "company_name": r.get("x_company_name") or "-",
                "processing_stage": stage_display,
                "awaiting_on": stage_awaiting,
                "created_on": (r.get("create_date") or "-")[:16],
                "last_update": (r.get("write_date") or "-")[:16],
            })

        return formatted

    except Exception as e:
        print(f"[DRILLDOWN] Error fetching drilldown records for {model}: {e}", flush=True)
        return []
