import os
import inspect
import asyncio
from core.config import SEND_INTERNAL_NOTIFICATION_SUBMISSION_DAILY
from routers.email import daily_notification_email

def run_daily_digest_job():
    # 1. Check the environmental control toggle safely
    env_control = str(SEND_INTERNAL_NOTIFICATION_SUBMISSION_DAILY).strip().lower()

    if env_control in ("0", "false", "no", "off"):
        print(
            f"[DAILY DIGEST SKIPPED] SEND_INTERNAL_NOTIFICATION_SUBMISSION_DAILY is set to '{env_control}'",
            flush=True
        )
        return

    print("[DAILY DIGEST] 07:00 GMT Trigger - Executing...", flush=True)

    try:
        # 2. Check if the function is async or sync and call accordingly
        if inspect.iscoroutinefunction(daily_notification_email):
            result = asyncio.run(daily_notification_email())
        else:
            result = daily_notification_email()

        print(f"[DAILY DIGEST SUCCESS] Result: {result}", flush=True)
    except Exception as e:
        print(f"[DAILY DIGEST ERROR] Failed to send digest: {str(e)}", flush=True)

if __name__ == "__main__":
    run_daily_digest_job()

