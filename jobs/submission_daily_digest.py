import os
import inspect
import asyncio
from types import SimpleNamespace
from core.config import BASE_URL
from routers.email import daily_notification_email
from datetime import datetime, timezone
from services.odoo_helpers import get_odoo_param

SEND_SUBMISSION_DAILY_DIGEST = int(get_odoo_param("payg.send_submission_daily_digest", default=1))

def run_daily_digest_job():
    env_control = str(SEND_SUBMISSION_DAILY_DIGEST).strip().lower()

    if env_control in ("0", "false", "no", "off"):
        print(
            f"[DAILY DIGEST SKIPPED] SEND_SUBMISSION_DAILY_DIGEST is set to '{env_control}'",
            flush=True
        )
        return
        
    current_gmt = datetime.now(timezone.utc).strftime("%H:%M")
    print(f"[DAILY DIGEST] {current_gmt} GMT Trigger - Executing...", flush=True)

    # Provide a minimal mock request object with base_url
    base_url = BASE_URL.rstrip("/")
    mock_request = SimpleNamespace(base_url=f"{base_url}/")

    try:
        if inspect.iscoroutinefunction(daily_notification_email):
            result = asyncio.run(daily_notification_email(mock_request))
        else:
            result = daily_notification_email(mock_request)

        print(f"[DAILY DIGEST SUCCESS] Result: {result}", flush=True)
    except Exception as e:
        print(f"[DAILY DIGEST ERROR] Failed to send digest: {str(e)}", flush=True)

if __name__ == "__main__":
    run_daily_digest_job()
