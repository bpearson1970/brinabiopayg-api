import json
from pathlib import Path

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"

def fetch_submissions_metrics(odoo, user: dict) -> list[int]:
    """
    Fetches live counts:
      - Received: log table x_order == 10
      - In Queue: onboarding table x_order >= 10 and < 40 (live snapshot)
      - Processed: log table x_order == 40
      - Cancelled: log table x_order == 300
    """
    user_type = user.get("x_user_type") or "client"
    
    # Base domains (if client, filter to their records if applicable)
    log_base_domain = []
    main_base_domain = []

    # If client, scope to their company/partner if the fields exist:
    # Example: if user.get("x_partner_id"):
    #     log_base_domain.append(("x_partner_id", "=", user["x_partner_id"][0]))
    #     main_base_domain.append(("x_partner_id", "=", user["x_partner_id"][0]))

    try:
        # 1. Received (log table, x_order = 10)
        received_domain = log_base_domain + [("x_stage_id.x_order", "=", 10)]
        received_count = odoo.execute_kw(
            "x_payg_onboarding_log", "search_count", [received_domain]
        )

        # 2. In Queue (main onboarding table snapshot: >= 10 and < 40)
        queue_domain = main_base_domain + [
            ("x_stage_id.x_order", ">=", 10),
            ("x_stage_id.x_order", "<", 40),
        ]
        in_queue_count = odoo.execute_kw(
            "x_payg_onboarding", "search_count", [queue_domain]
        )

        # 3. Processed (log table, x_order = 40)
        processed_domain = log_base_domain + [("x_stage_id.x_order", "=", 40)]
        processed_count = odoo.execute_kw(
            "x_payg_onboarding_log", "search_count", [processed_domain]
        )

        # 4. Cancelled (log table, x_order = 300)
        cancelled_domain = log_base_domain + [("x_stage_id.x_order", "=", 300)]
        cancelled_count = odoo.execute_kw(
            "x_payg_onboarding_log", "search_count", [cancelled_domain]
        )

        return [received_count, in_queue_count, processed_count, cancelled_count]

    except Exception as e:
        print(f"[DASHBOARD] Error fetching submission metrics: {e}", flush=True)
        return [0, 0, 0, 0]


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

    # Fetch live data for Submissions chart
    submissions_live_data = fetch_submissions_metrics(odoo, user)

    for row in role_data.get("rows", []):
        row_charts = []
        for chart_id in row.get("charts", []):
            if chart_id in charts_catalog:
                chart = dict(charts_catalog[chart_id])

                # Inject live numbers into submissions_pipeline
                if chart_id == "submissions_pipeline":
                    chart["series"] = [{
                        "name": chart["title"],
                        "data": submissions_live_data
                    }]

                row_charts.append(chart)

        resolved_rows.append({
            "row_id": row.get("row_id"),
            "columns": row.get("columns", 3),
            "charts": row_charts
        })

    return {
        "dashboard_title": dashboard_title,
        "rows": resolved_rows
    }
