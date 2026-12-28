# routers/general.py
import os
import json
from datetime import datetime, timezone
from fastapi import APIRouter, Request, HTTPException
from core.lifespan import reschedule_daily_digest

from core.config import (
    VERSION_FILE_PATH, 
    EVENT_DIR, 
    LOG_DIR,
    load_all_odoo_params,
)

from services.odoo_helpers import (
    run_studio_link,
)

from services.odoo_client import odoo

router = APIRouter(tags=["System, Diagnostics and General"])

@router.get("/")
def home():
    return {"message": "Welcome to BrinaBioPAYG API"}

@router.get("/version.json")
def get_version(request: Request):
    if os.path.exists(VERSION_FILE_PATH):
        try:
            with open(VERSION_FILE_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass

    current_ver = getattr(request.app.state, "current_version", "1.0.0")
    return {"version": current_ver}


@router.post("/event")
async def receive_event(request: Request):
    event_data = await request.json()
    submission_reference = event_data.get("x_submit_reference")
    if not submission_reference:
        raise HTTPException(status_code=400, detail="Missing x_submit_reference in payload.")

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    file_name = os.path.join(EVENT_DIR, f"{submission_reference}_{timestamp}.json")

    with open(file_name, "w", encoding="utf-8") as f:
        json.dump(event_data, f, indent=4)

    return {"status": "Event received"}


@router.post("/log")
async def receive_log(request: Request):
    log_data = await request.json()
    submission_reference = log_data.get("x_submit_reference")
    if not submission_reference:
        raise HTTPException(status_code=400, detail="Missing x_submit_reference in payload.")

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    file_name = os.path.join(LOG_DIR, f"{submission_reference}_{timestamp}.json")

    with open(file_name, "w", encoding="utf-8") as f:
        json.dump(log_data, f, indent=4)

    return {"status": "Log received"}

@router.get("/api/v1/actions/studio_link")
@router.post("/api/v1/actions/studio_link")
async def trigger_studio_link_webhook(request: Request):
    """Odoo or external webhook for creating a studio link for fields created in Odoo outside Studio."""
    result = run_studio_link()
    return {"status": "success", **result}

@router.get("/api/v1/actions/reload-config")
@router.post("/api/v1/actions/reload-config")
async def reload_odoo_config_webhook(request: Request):
    """
    Reloads all payg. parameters from Odoo into FastAPI memory.
    """

    # 2. Refresh the in-memory cache
    print("[WEBHOOK TRIGGER] Reloading Odoo system parameters...", flush=True)
    reloaded_params = load_all_odoo_params()

    # 3. Reschedule the daily digest job live!
    reschedule_daily_digest()
    
    return {
        "status": "success",
        "message": f"Successfully reloaded {len(reloaded_params)} parameters",
        "keys": list(reloaded_params.keys())
    }
