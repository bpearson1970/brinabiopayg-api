# core/lifespan.py

import os
import json
from contextlib import asynccontextmanager
from fastapi import FastAPI
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from services.odoo_client import odoo
from sync_versions import sync_versions_to_odoo, get_current_version
from core.config import BASE_URL
from services.odoo_helpers import load_all_odoo_params, get_odoo_param
from jobs.submission_daily_digest import run_daily_digest_job

def sync_odoo_webhook_urls():
    """
    Finds Server Actions via their External ID (module.name) from a JSON config
    and updates their webhook URL to match the current API base URL.
    """
    config_path = "config/odoo_webhooks.json"
    if not os.path.exists(config_path):
        print(f"[WEBHOOK SYNC] Config file not found at {config_path}", flush=True)
        return

    try:
        with open(config_path, "r", encoding="utf-8") as f:
            webhook_configs = json.load(f)
    except Exception as e:
        print(f"[WEBHOOK SYNC ERROR] Failed to load {config_path}: {e}", flush=True)
        return

    # Resolve API_BASE_URL from environment
    base_url = BASE_URL
    if not base_url:
        print("[WEBHOOK SYNC] No BASE_URL defined; skipping webhook sync.", flush=True)
        return

    print(f"[WEBHOOK SYNC] Starting sync for {len(webhook_configs)} webhook(s) to base: {base_url}...", flush=True)

    for item in webhook_configs:
        description = item.get("description", "Unnamed Webhook")
        ext_id = item.get("external_id", "")
        endpoint_path = item.get("endpoint_path", "").lstrip("/")

        if not ext_id or "." not in ext_id:
            print(f"[WEBHOOK SYNC] Skipping invalid external_id '{ext_id}' ({description})", flush=True)
            continue

        module, name = ext_id.split(".", 1)
        target_webhook_url = f"{base_url}/{endpoint_path}"

        try:
            # 1. Resolve Server Action ID from ir.model.data using module and name
            data_records = odoo.execute_kw(
                "ir.model.data",
                "search_read",
                [[
                    ["module", "=", module],
                    ["name", "=", name]
                ]],
                {"fields": ["res_id"], "limit": 1}
            )

            if not data_records or not data_records[0].get("res_id"):
                print(f"[WEBHOOK SYNC] Could not find Server Action for External ID: {ext_id} ({description})", flush=True)
                continue

            action_id = data_records[0]["res_id"]

            # 2. Update webhook_url on ir.actions.server
            odoo.execute_kw(
                "ir.actions.server",
                "write",
                [[action_id], {"webhook_url": target_webhook_url}]
            )

            print(f"[WEBHOOK SYNC SUCCESS] [{description}] Action #{action_id} -> {target_webhook_url}", flush=True)

        except Exception as e:
            print(f"[WEBHOOK SYNC ERROR] Failed to update '{description}' ({ext_id}): {e}", flush=True)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 1. Sync webhook URL to Odoo
    sync_odoo_webhook_urls()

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
    
    # 4. Start Background Scheduler for Daily Digest
    DAILY_DIGEST_TIME_GMT = get_odoo_param("payg.daily_digest_time_gmt", default="7:00")

    raw_time = DAILY_DIGEST_TIME_GMT
    # Parse raw_time into integer hour and minute with safe fallbacks
    try:
        time_parts = str(raw_time).strip().split(":")
        daily_digest_hour = int(time_parts[0])
        daily_digest_minute = int(time_parts[1]) if len(time_parts) > 1 else 0
    except Exception as e:
        print(f"[SCHEDULER WARN] Could not parse digest time '{raw_time}', defaulting to 07:00 GMT: {e}", flush=True)
        daily_digest_hour = 7
        daily_digest_minute = 0
    
    hour_string = str(daily_digest_hour).strip().zfill(2)
    minute_string = str(daily_digest_minute).strip().zfill(2)
    scheduler = BackgroundScheduler(timezone="UTC")
    scheduler.add_job(
        get_odoo_param("payg.run_submissions_daily_digest_job", default="not set"),
        "cron",
        hour=daily_digest_hour,
        minute=daily_digest_minute,
        second=0,
        misfire_grace_time=3600,
        id="payg_submission_daily_digest"
    )
    scheduler.start()
    app.state.scheduler = scheduler
    print(f"[SCHEDULER] Daily digest scheduled for {hour_string}:{minute_string} GMT (UTC)", flush=True)

    yield

    # Shutdown logic
    print("[SCHEDULER] Shutting down background scheduler...", flush=True)
    scheduler.shutdown()
    print("[SERVER LIFESPAN] Shutting down...", flush=True)

def reschedule_daily_digest() -> bool:
    """
    Reads the latest 'payg.daily_digest_time_gmt' from get_odoo_param
    and updates the active APScheduler cron job on the fly.
    """
    job_id = get_odoo_param("payg.run_submissions_daily_digest_job", default="not set")
    
    # 1. Check if the job exists in the scheduler
    if not scheduler.get_job(job_id):
        print(f"[SCHEDULER] Job '{job_id}' not found to reschedule.", flush=True)
        return False

    # 2. Read latest time from in-memory config
    raw_time = get_odoo_param("payg.daily_digest_time_gmt", default="07:00")
    try:
        parts = str(raw_time).strip().split(":")
        hour = int(parts[0])
        minute = int(parts[1]) if len(parts) > 1 else 0
    except Exception as e:
        print(f"[SCHEDULER WARN] Error parsing time '{raw_time}', defaulting to 07:00: {e}", flush=True)
        hour, minute = 7, 0

    # 3. Live update the trigger in APScheduler
    trigger = CronTrigger(hour=hour, minute=minute, second=0, timezone="UTC")
    scheduler.reschedule_job(job_id, trigger=trigger)
    
    h_str = str(hour).zfill(2)
    m_str = str(minute).zfill(2)
    print(f"[SCHEDULER RESCHEDULED] Daily digest successfully updated to {h_str}:{m_str} GMT", flush=True)
    return True
