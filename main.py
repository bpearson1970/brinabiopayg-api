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
# ONBOARDING FORM & RECEIPT
# ============================================================================
@app.get("/onboard/{client_code}")
async def onboard_form(request: Request, client_code: str):
    with open(CLIENT_MAP_FILE) as f:
        client_map = json.load(f)

    client_info = client_map.get(client_code)
    if not client_info:
        raise HTTPException(status_code=404, detail="Unknown onboarding code")

    with open(SECTION_CATALOG) as f:
        catalog = json.load(f).get("sections", {})

    client_sections = client_info.get("sections", {})
    form_sections = []
    for section_key, section_meta in catalog.items():
        version_name = client_sections.get(section_key)
        if version_name and version_name != "none":
            version_entry = section_meta.get("versions", {}).get(version_name)
            if version_entry and version_entry.get("file"):
                form_sections.append({
                    "key": section_key,
                    "title": section_meta.get("title", ""),
                    "file": f"includes/{version_entry['file']}"
                })

    return templates.TemplateResponse(
        request=request,
        name=client_info["template"],
        context={
            "client_code": client_code,
            "client_id": client_info["client_id"],
            "company_name": client_info["company_name"],
            "show_company_name": client_info.get("show_company_name", False),  # <--- Defaults to False if omitted
            "logo": client_info["logo"],
            "active": client_info["active"],
            "form_sections": form_sections,
            "version": request.app.state.current_version,
            **get_html_branding_context(),  # Unpacks "header_logo" and "footer_logo" automatically
        }
    )


@app.post("/onboard")
async def onboard_submit(request: Request):
    payload = await request.json()
    payload["x_ip_address"] = get_client_ip(request)
    payload["x_user_agent"] = parse_user_agent(request.headers.get("user-agent", ""))

    submission_reference = payload.get("x_submit_reference")
    if not submission_reference:
        return {"success": False, "message": "Submission reference missing."}

    file_name = os.path.join(ONBOARD_SUBMISSIONS_DIR, f"{submission_reference}.json")
    with open(file_name, "w", encoding="utf-8") as file:
        json.dump(payload, file, indent=4)

    odoo_record_id = create_onboarding_record(payload)
    return {
        "success": True,
        "submission_reference": submission_reference,
        "odoo_record_id": odoo_record_id
    }


@app.get("/receipt")
async def receipt(
    request: Request,
    submission_reference: str = "",
    company_name: str = "",
    submitted_by: str = "",
    version: str = "",
    submitted_timestamp: str = "",
    active: str = ""
):
    return templates.TemplateResponse(
        request=request,
        name="brinapayg_onboard_receipt.html",
        context={
            "submission_reference": submission_reference,
            "company_name": company_name,
            "submitted_by": submitted_by,
            "version": version,
            "submitted_timestamp": submitted_timestamp,
            "ip_address": get_client_ip(request),
            "user_agent": parse_user_agent(request.headers.get("user-agent", "")),
            "active": active,
            **get_html_branding_context(),  # Unpacks "header_logo" and "footer_logo" automatically
        }
    )


@app.post("/generate-receipt-pdf")
async def receipt_pdf(request: Request):
    data = await request.json()
    html_content = templates.get_template("brinapayg_onboard_receipt.html").render(
        submission_reference=data["submission_reference"],
        company_name=data["company_name"],
        submitted_by=data["submitted_by"],
        version=data["version"],
        submitted_timestamp=data["submitted_timestamp"],
        active=data["active_value"],
        ip_address=get_client_ip(request),
        user_agent=parse_user_agent(request.headers.get("user-agent", "")),
        **get_html_branding_context(),  # Unpacks "header_logo" and "footer_logo" automatically
    )

    pdf = HTML(string=html_content).write_pdf(zoom=0.8)
    pdf_base64 = base64.b64encode(pdf).decode("utf-8")

    return {
        "success": True,
        "submission_reference": data["submission_reference"],
        "filename": f"PAYG_Submission_Receipt_{data['submission_reference']}.pdf",
        "pdf_base64": pdf_base64
    }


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
