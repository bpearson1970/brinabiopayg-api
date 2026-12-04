# main.py

import os
import json
import random
import secrets
import base64

from datetime import datetime, timezone
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import JSONResponse, FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from weasyprint import HTML

# Project Services & Helpers
from services.odoo_client import odoo
from services.odoo_helpers import post_chatter_note, update_onboarding_stage
from services.utils import get_client_ip, parse_user_agent
from odoo_onboard import create_onboarding_record
from utils.doc_helpers import get_html_branding_context

from routers.comm import router as comm_router
from routers.email import router as email_router
from routers.onboard import router as onboard_router


from core.config import (
    API_BASE_URL,
    API_KEY,
    UNDER_MAINTENANCE,
    CLIENT_MAP_FILE,
    SECTION_CATALOG,
    VERSION_FILE_PATH,
    EVENT_DIR,
    LOG_DIR,
    ONBOARD_SUBMISSIONS_DIR,
)
from core.lifespan import lifespan

# ============================================================================
# FASTAPI APP, TEMPLATES & MIDDLEWARE
# ============================================================================
app = FastAPI(lifespan=lifespan)
app.mount("/static", StaticFiles(directory="static"), name="static")

templates = Jinja2Templates(directory="templates")
jinja_env = templates.env

with open("templates/maintenance.html", "r") as f:
    MAINTENANCE_HTML = f.read()


@app.middleware("http")
async def maintenance_middleware(request: Request, call_next):
    if UNDER_MAINTENANCE:
        if request.url.path in ["/health", "/ping"] or request.url.path.startswith("/static/"):
            return await call_next(request)

        return HTMLResponse(
            content=MAINTENANCE_HTML,
            status_code=503,
            headers={"Retry-After": "1800", "Cache-Control": "no-store"}
        )
    return await call_next(request)

app.include_router(comm_router)
app.include_router(email_router)
app.include_router(onboard_router)

# ============================================================================
# HEALTH & UTILITY ENDPOINTS
# ============================================================================
@app.get("/")
def root():
    return {"status": "ok", "message": "BrinaBio PAYG API running"}


@app.get("/version.json")
async def get_version_json():
    if os.path.exists(VERSION_FILE_PATH):
        return FileResponse(VERSION_FILE_PATH, media_type="application/json")
    return JSONResponse(content=[], status_code=200)


@app.get("/onboard")
async def onboard_status():
    return {"status": "ok", "message": "Onboarding endpoint ready"}

# ============================================================================
# AUDIT & EVENT INGESTION
# ============================================================================
@app.post("/event")
async def receive_event(request: Request):
    if request.headers.get("Authorization") != f"Bearer {API_KEY}":
        raise HTTPException(status_code=401, detail="Unauthorized")

    payload = await request.json()
    filename = f"event_{datetime.utcnow().strftime('%Y%m%dT%H%M%S')}_{random.randint(10000, 99999)}.tmp"
    with open(os.path.join(EVENT_DIR, filename), "w") as f:
        json.dump(payload, f)
    return {"status": "success", "file": filename}


@app.post("/log")
async def receive_log(request: Request):
    if request.headers.get("Authorization") != f"Bearer {API_KEY}":
        raise HTTPException(status_code=401, detail="Unauthorized")

    payload = await request.json()
    filename = f"logdump_{datetime.utcnow().strftime('%Y%m%dT%H%M%S')}_{random.randint(10000, 99999)}.tmp"
    with open(os.path.join(LOG_DIR, filename), "w") as f:
        json.dump(payload, f)
    return {"status": "success", "file": filename}
