# main.py

import os
import json
import random
import secrets
import base64

from datetime import datetime, timezone
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request, HTTPException, Form
from fastapi.responses import JSONResponse, FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from weasyprint import HTML
from typing import Tuple, Optional

# Project Services & Helpers
from services.odoo_client import odoo
from services.odoo_helpers import post_chatter_note, update_onboarding_stage, supersede_older_comms
from services.mailer import send_email_with_attachments
from services.utils import get_client_ip, parse_user_agent, load_image_b64, generate_email_pdf
from sync_versions import sync_versions_to_odoo, get_current_version
from odoo_onboard import create_onboarding_record
from utils.doc_helpers import get_email_branding_attachments
from utils.doc_helpers import get_html_branding_context
from services.utils import render_feedback

# ============================================================================
# CONFIGURATION & ENVIRONMENT VARIABLES
# ============================================================================
API_BASE_URL = os.getenv("BASE_URL", "https://brinabiopayg-api-dev.onrender.com").rstrip("/")
API_KEY = os.getenv("BRINABIOPAYG_API_KEY", "")
UNDER_MAINTENANCE = os.getenv("UNDER_MAINTENANCE", "0") == "1"

# Base & Config Directories
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_DIR = os.path.join(BASE_DIR, "config")

# Config Files
CLIENT_MAP_FILENAME = os.getenv("CLIENT_MAP_FILE", "client_map.json")
CLIENT_MAP_FILE = os.path.join(CONFIG_DIR, CLIENT_MAP_FILENAME)
VERSION_FILE_PATH = os.path.join(CONFIG_DIR, "version.json")
SECTION_CATALOG = os.path.join(CONFIG_DIR, "section_catalog.json")

# Storage Directories
DATA_DIR = "/var/data"
EVENT_DIR = os.path.join(DATA_DIR, "event_deposit")
LOG_DIR = os.path.join(DATA_DIR, "log_deposit")
ONBOARD_SUBMISSIONS_DIR = os.path.join(DATA_DIR, "onboard", "submissions")

for directory in [EVENT_DIR, LOG_DIR, ONBOARD_SUBMISSIONS_DIR]:
    os.makedirs(directory, exist_ok=True)


# ============================================================================
# LIFESPAN & STARTUP
# ============================================================================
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


# ============================================================================
# EMAIL WORKFLOW & DISPATCH
# ============================================================================
@app.post("/api/v1/email/send-submission-review")
async def send_submission_review(request: Request):
    try:
        body = await request.json()
    except Exception:
        body = {}

    rec_id = body.get("id") or body.get("_id")
    ref = body.get("x_name")
    if not rec_id and not ref:
        raise HTTPException(status_code=400, detail="Payload must include 'id' or 'x_name'.")

    fields_to_read = [
        "id", "x_name", "x_company_name", "x_submitted_by_name", "x_submitter_type_value",
        "x_submitted_timestamp", "x_primary_contact_name", "x_primary_contact_email",
        "x_secondary_contact_email", "x_submission_receipt_pdf", "x_submission_receipt_filename",
        "x_submission_report_pdf", "x_submission_report_filename",
    ]

    domain = [("id", "=", int(rec_id))] if rec_id else [("x_name", "=", str(ref).strip())]

    records = odoo.execute_kw(
        "x_payg_onboarding", 
        "search_read", 
        [domain],  # <--- MUST BE WRAPPED IN [ ]
        {"fields": fields_to_read, "limit": 1}
    )
    if not records:
        raise HTTPException(status_code=404, detail="Record not found in Odoo.")

    rec = records[0]
    odoo_id = rec["id"]
    submission_reference = rec.get("x_name") or str(odoo_id)
    company_name = rec.get("x_company_name") or "N/A"
    primary_email = (rec.get("x_primary_contact_email") or "").strip()
    secondary_email = (rec.get("x_secondary_contact_email") or "").strip() or None

    if not primary_email:
        raise HTTPException(status_code=400, detail="Missing required recipient email.")

    receipt_pdf_b64 = rec.get("x_submission_receipt_pdf")
    report_pdf_b64 = rec.get("x_submission_report_pdf")
    if not receipt_pdf_b64:
        raise HTTPException(status_code=400, detail="Missing mandatory receipt PDF.")
    if not report_pdf_b64:
        raise HTTPException(status_code=400, detail="Missing mandatory report PDF.")

    receipt_filename = rec.get("x_submission_receipt_filename") or f"Submission_Receipt_{submission_reference}.pdf"
    report_filename = rec.get("x_submission_report_filename") or f"Submission_Report_{submission_reference}.pdf"

    submitted_by_name = rec.get("x_submitted_by_name") or "Client"
    submitter_type = rec.get("x_submitter_type_value") or "Primary Contact"
    submitted_by = f"{submitted_by_name} ({submitter_type})"
    submitted_timestamp = rec.get("x_submitted_timestamp") or ""
    primary_contact_name = rec.get("x_primary_contact_name") or submitted_by_name

    bbpayg_logo_b64 = load_image_b64("static/images/BrinaBioPAYG.png")
    brina_medical_b64 = load_image_b64("static/images/BrinaMedical.png")
    payg_sign_b64 = load_image_b64("static/images/PAYG_On-boarding_Team_Signature.png")

    attachments = [
        {"filename": receipt_filename, "content_bytes_b64": receipt_pdf_b64, "content_type": "application/pdf", "is_inline": False},
        {"filename": report_filename, "content_bytes_b64": report_pdf_b64, "content_type": "application/pdf", "is_inline": False},
    ]
    # Merge with standard brand assets - logos and signature image
    attachments.extend(get_email_branding_attachments())

    # 1. Close older comms records
    supersede_older_comms(odoo_id)

    # 2. Token & Feedback URLs
    comm_token = secrets.token_urlsafe(32)
    url_confirm = f"{API_BASE_URL}/api/v1/comm/feedback?token={comm_token}&action=confirm"
    url_changes = f"{API_BASE_URL}/api/v1/comm/feedback?token={comm_token}&action=changes"
    url_question = f"{API_BASE_URL}/api/v1/comm/feedback?token={comm_token}&action=question"

    # 3. Create comms record
    now_utc_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    recipient_display = f"{primary_email} | {secondary_email}" if secondary_email else primary_email

    odoo.execute_kw(
        "x_payg_onboarding_comm",
        "create",
        [{
            "x_name": f"Submission Review - {company_name}",
            "x_onboarding_id": odoo_id,
            "x_token": comm_token,
            "x_comm_type": "Submission Review",
            "x_recipient": recipient_display,
            "x_sent": now_utc_str,
            "x_open": True,
         }]
    )

    # 4. Render Email Template
    email_html = jinja_env.get_template("email_payg_client_submission.html").render(
        base_url=API_BASE_URL,
        company_name=company_name,
        primary_contact_name=primary_contact_name,
        primary_email=primary_email,
        secondary_email=secondary_email,
        submitted_by=submitted_by,
        submitted_by_name=submitted_by_name,
        submitter_type=submitter_type,
        submitted_timestamp=submitted_timestamp,
        submission_reference=submission_reference,
        receipt_filename=receipt_filename,
        report_filename=report_filename,
        url_confirm=url_confirm,
        url_amend=url_changes,
        url_question=url_question,
    )
    email_subject = f"PAYG Onboarding Submission Confirmation - {company_name} ({submission_reference})"

    # 5. Dispatch email
    send_result = send_email_with_attachments(
        to_email=primary_email,
        subject=email_subject,
        html_content=email_html,
        attachments=attachments,
        cc_email=secondary_email
    )
    if not send_result.get("success"):
        raise HTTPException(status_code=500, detail=f"Email dispatch failed: {send_result.get('error')}")

    # 6. Generate snapshot PDF & attach to Chatter
    email_pdf_filename = f"Email_Dispatched_{submission_reference}.pdf"
    email_pdf_b64 = generate_email_pdf(email_html, bbpayg_logo_b64, brina_medical_b64, payg_sign_b64)

    attachment_id = odoo.execute_kw(
        "ir.attachment",
        "create",
        [{
            "name": email_pdf_filename,
            "raw": email_pdf_b64,
            "res_model": "x_payg_onboarding",
            "res_id": odoo_id
        }]
    )

    chatter_body = (
        f"<p><b>PAYG Automated Mailer:</b> Confirmation email dispatched via M365.</p>"
        f"<ul>"
        f"<li><b>To:</b> {primary_email}</li>"
        f"{f'<li><b>Cc:</b> {secondary_email}</li>' if secondary_email else ''}"
        f"<li><b>Client Attachments:</b> <i>{receipt_filename}</i>, <i>{report_filename}</i></li>"
        f"<li><b>Email Snapshot:</b> Attached below (<i>{email_pdf_filename}</i>)</li>"
        f"</ul>"
    )
    post_chatter_note("x_payg_onboarding", odoo_id, chatter_body, attachment_ids=[attachment_id])

    # 7. Advance stage to order 30 and write to audit log
    update_onboarding_stage(
        onboarding_id=odoo_id,
        stage_order=30,
        action_label=f"Submission Email Dispatched to {primary_email}",
        notes=f"Dispatched with {receipt_filename} and {report_filename} attached."
    )

    return {
        "status": "success",
        "reference": submission_reference,
        "recipient": primary_email,
        "cc": secondary_email,
        "attachments": [receipt_filename, report_filename]
    }


# ============================================================================
# CLIENT FEEDBACK ENDPOINTS (Review Links)
# ============================================================================

from typing import Tuple, Optional

def get_valid_comm(token: str) -> Tuple[Optional[dict], Optional[HTMLResponse]]:
    """
    Validates token and checks if the communication record is still open.
    Returns (comm_dict, None) if valid and open.
    Returns (None, error_response) if invalid or already submitted.
    """
    comms = odoo.execute_kw(
        "x_payg_onboarding_comm",
        "search_read",
        [[("x_token", "=", token)]],
        {"fields": ["id", "x_open", "x_onboarding_id", "x_response_action"], "limit": 1}
    )

    if not comms:
        return None, render_feedback(
            title="Link Not Found",
            heading="Invalid Verification Link",
            message_body="This verification link is invalid or has expired.",
            show_thanks=False,
            badge_color="#dc2626",
            icon="✕",
        )

    comm = comms[0]
    if not comm.get("x_open"):
        prior = comm.get("x_response_action") or "response"
        return None, render_feedback(
            title="Response Already Recorded",
            heading="Response Already Submitted",
            message_body=f"We already received a {prior.title()} response for this onboarding record.",
            show_thanks=False,
            badge_color="#FA9500",
            icon="!",
        )

    return comm, None

@app.get("/api/v1/comm/feedback", response_class=HTMLResponse)
def handle_comm_feedback_get(request: Request, token: str, action: str):
    comm, error_response = get_valid_comm(token)
    if error_response:
        return error_response

    comm_id = comm["id"]
    onboarding_id = comm["x_onboarding_id"][0] if isinstance(comm["x_onboarding_id"], (list, tuple)) else comm["x_onboarding_id"]
    now_utc_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    ip_address = get_client_ip(request)
    user_agent = parse_user_agent(request.headers.get("user-agent", ""))

    # 1. Immediate Confirm
    if action == "confirm":
        odoo.execute_kw(
            "x_payg_onboarding_comm",
            "write",
            [[comm_id], {
                "x_open": False,
                "x_response_action": "Submission Confirmed",
                "x_response_timestamp": now_utc_str,
                "x_close_reason": "Client Response - Submission confirmed",
                "x_response_notes": f"Confirmation received from IP address {ip_address} using {user_agent}"
            }]
        )
        chatter_body = (
            "<p><strong>[Client Feedback: Confirmed]</strong><br/>"
            f"The client verified and confirmed their submission details via the email review link at {now_utc_str} UTC.</p>"
        )
        post_chatter_note("x_payg_onboarding", onboarding_id, chatter_body)

        # Advance stage 40 and write to audit log
        update_onboarding_stage(
            onboarding_id = onboarding_id,
            stage_order = 40,
            action_label = "Confirmation of Submission Received",
            notes = f"Confirmation received from IP address {ip_address} using {user_agent}"
        )
        
        return render_feedback(
            title="Details Confirmed",
            heading="Submission Details Confirmed",
            message_body="Your verification has been recorded and our onboarding team has been notified.",
            show_thanks=True,
            badge_color="#16a34a",
            icon="✓",
        )

    # 2. Changes / Questions Form
    is_change = (action == "changes")
    return render_feedback(
        title="Request Submission Changes" if is_change else "Have a Question?",
        heading="Request Submission Changes" if is_change else "Have a Question?",
        show_form=True,
        form_prompt="Please specify what changes you would like to request:" if is_change else "Please enter your question below:",
        token=token,
        action=action,
        badge_color="#ea580c" if is_change else "#E7E200",
        icon="✎" if is_change else "?",
    )


@app.post("/api/v1/comm/feedback", response_class=HTMLResponse)
def handle_comm_feedback_post(request: Request, token: str = Form(...), action: str = Form(...), notes: str = Form(...)):
    comm, error_response = get_valid_comm(token)
    if error_response:
        return error_response

    comm_id = comm["id"]
    onboarding_id = comm["x_onboarding_id"][0] if isinstance(comm["x_onboarding_id"], (list, tuple)) else comm["x_onboarding_id"]
    now_utc_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    ip_address = get_client_ip(request)
    user_agent = parse_user_agent(request.headers.get("user-agent", ""))

    odoo.execute_kw(
        "x_payg_onboarding_comm",
        "write",
        [[comm_id], {
            "x_open": False,
            "x_response_action": action,
            "x_response_notes": notes.strip(),
            "x_response_timestamp": now_utc_str,
            "x_close_reason": "Client Response - Refer to notes",
        }]
    )

    action_label = "Change Request" if action == "changes" else "Client Question"
    chatter_body = (
        f"<strong>[Client Feedback: {action_label}]</strong><br/>"
        f"<strong>Notes:</strong><br/>"
        f"<blockquote style='margin: 8px 0; padding: 8px 12px; background: #f9fafb; border-left: 3px solid #ea580c;'>"
        f"{notes.strip()}"
        f"</blockquote>"
        f"<em>Received via secure review link at {now_utc_str} UTC.</em>"
    )
    post_chatter_note("x_payg_onboarding", onboarding_id, chatter_body)

    # Advance stage 50 (Amendment) or 60 (Question) and write to audit log
    if action == "changes":
        stage_order = 50
        action_label = "Request for amendment received"
    else:
        stage_order = 60
        action_label = "Request for further information received"    

    update_onboarding_stage(
        onboarding_id = onboarding_id,
        stage_order = 40,
        action_label = "Confirmation of Submission Received",
        notes = f"Request received from IP address {ip_address} using {user_agent}"
    )
    
    return render_feedback(
        title="Feedback Received",
        heading="Thank You",
        message_body="Your notes have been submitted and attached directly to your onboarding file. Our team will review them promptly.",
        show_thanks=True,
        badge_color="#16a34a",
        icon="✓",
    )

