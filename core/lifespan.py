# core/lifespan.py
from contextlib import asynccontextmanager
from fastapi import FastAPI

from services.odoo_client import odoo
from sync_versions import sync_versions_to_odoo, get_current_version
from core.config import API_BASE_URL


def sync_odoo_webhook_url():
    """Finds the Server Action via its External ID and updates its webhook URL."""
    try:
        data_records = odoo.execute_kw(
            "ir.model.data",
            "search_read",
            [[
                ["module", "=", "studio_customization"],
                ["name", "=", "payg_send_submission_email"]
            ]],
            {"fields": ["res_id"], "limit": 1}
        )
        if not data_records:
            print("[WEBHOOK SYNC] Could not find Server Action external ID.", flush=True)
            return

        action_id = data_records[0]["res_id"]
        target_webhook_url = f"{API_BASE_URL}/api/v1/email/send-submission-review"

        odoo.execute_kw(
            "ir.actions.server",
            "write",
            [[action_id], {"webhook_url": target_webhook_url}]
        )
        print(f"[WEBHOOK SYNC] Action #{action_id} URL set to: {target_webhook_url}", flush=True)
    except Exception as e:
        print(f"[WEBHOOK SYNC ERROR] Failed to update Odoo webhook URL: {e}", flush=True)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 1. Sync webhook URL to Odoo
    sync_odoo_webhook_url()

    # 2. Sync version to Odoo
    app.state.current_version_id = False
    try:
        app.state.current_version = sync_versions_to_odoo()
    except Exception as e:
        print(f"[STARTUP] Version sync fallback: {e}", flush=True)
        app.state.current_version = get_current_version()

    # 3. Resolve version ID
    try:
        if app.state.current_version:
            records = odoo.search_read(
                "x_payg_version",
                [("x_name", "=", app.state.current_version)],
                ["id"],
                limit=1
            )
            if records:
                app.state.current_version_id = records[0]["id"]
    except Exception as e:
        print(f"[STARTUP] Could not resolve version record ID: {e}", flush=True)

    yield
