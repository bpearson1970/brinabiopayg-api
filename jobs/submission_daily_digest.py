import os
import requests
from core.config import (
  SEND_INTERNAL_NOTIFICATION_SUBMISSION_DAILY,
  API_BASE_URL
)

def run_daily_digest_job():
    # 1. Check the environmental control toggle
    env_control = SEND_INTERNAL_NOTIFICATION_SUBMISSION_DAILY

    if env_control in ("0", "false", "no", "off"):
        print(
            f"[DAILY DIGEST SKIPPED] SEND_INTERNAL_NOTIFICATION_SUBMISSION_DAILY is set to '{env_control}'",
            flush=True
        )
        return

    print("[DAILY DIGEST] 07:00 GMT Trigger - Starting email dispatch...", flush=True)

    # 2. Call your internal endpoint (or invoke daily_notification_email directly)
    api_base_url = os.getenv("API_BASE_URL", "http://localhost:8000").rstrip("/")
    url = f"{api_base_url}/api/v1/email/send-daily-notification"

    try:
        response = requests.post(url, json={"source": "daily_scheduler"}, timeout=60)
        if response.status_code == 200:
            print(f"[DAILY DIGEST SUCCESS] Daily notification sent successfully: {response.text}", flush=True)
        else:
            print(f"[DAILY DIGEST ERROR] Failed with status {response.status_code}: {response.text}", flush=True)
    except Exception as e:
        print(f"[DAILY DIGEST EXCEPTION] Could not dispatch digest: {str(e)}", flush=True)

if __name__ == "__main__":
    run_daily_digest_job()
