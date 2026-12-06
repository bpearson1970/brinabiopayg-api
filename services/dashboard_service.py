import json
from pathlib import Path

# Points to your project's config directory
CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"

def load_user_dashboard(user_type: str, client_group: str = "all") -> dict:
    """
    Reads dashboard_user.json and dashboard_charts.json, matches
    the user's role to the charts catalog, and returns the combined structure.
    """
    charts_file = CONFIG_DIR / "dashboard_charts.json"
    user_file = CONFIG_DIR / "dashboard_user.json"

    # Fallbacks in case files aren't created yet
    charts_catalog = {}
    user_config = {}

    if charts_file.exists():
        with open(charts_file, "r", encoding="utf-8") as f:
            charts_catalog = json.load(f).get("charts", {})

    if user_file.exists():
        with open(user_file, "r", encoding="utf-8") as f:
            user_config = json.load(f).get("roles", {})

    # Default to 'client' if role is unknown or missing
    role_data = user_config.get(user_type, user_config.get("client", {}))

    # If client, check for specific group or default to 'all'
    if user_type == "client":
        groups = role_data.get("groups", {})
        role_data = groups.get(client_group, groups.get("all", {}))

    dashboard_title = role_data.get("dashboard_title", "PAYG Portal Dashboard")
    resolved_rows = []

    # Map chart IDs from user config to the actual chart definitions
    for row in role_data.get("rows", []):
        row_charts = []
        for chart_id in row.get("charts", []):
            if chart_id in charts_catalog:
                row_charts.append(charts_catalog[chart_id])
        
        resolved_rows.append({
            "row_id": row.get("row_id"),
            "columns": row.get("columns", 3),
            "charts": row_charts
        })

    print(f"[DASHBOARD] user_type: {user_type}, found {len(resolved_rows)} rows", flush=True)

    return {
        "dashboard_title": dashboard_title,
        "rows": resolved_rows
    }
