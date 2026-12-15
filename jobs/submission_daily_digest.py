import os
import requests
from core.config import (
  SEND_INTERNAL_NOTIFICATION_SUBMISSION_DAILY
)
from routers.email import submissions_daily_digest

def run_daily_digest_job():
    # 1. Check the environmental control toggle
    env_control = SEND_INTERNAL_NOTIFICATION_SUBMISSION_DAILY

    if env_control in ("0", "false", "no", "off"):
        print(
            f"[DAILY DIGEST SKIPPED] SEND_INTERNAL_NOTIFICATION_SUBMISSION_DAILY is set to '{env_control}'",
            flush=True
        )
        return

    print("[DAILY DIGEST] 07:00 GMT Trigger - Executing...", flush=True)
    # Direct Python call: faster, zero network/port issues
    result = send_daily_notification_handler()
    print(f"[DAILY DIGEST SUCCESS] Result: {result}", flush=True)

if __name__ == "__main__":
    run_daily_digest_job()
