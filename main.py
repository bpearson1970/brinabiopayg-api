# main.py

import os
import json
import base64
import secrets
from datetime import datetime, timezone
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, HTTPException, Form
from fastapi.responses import JSONResponse, FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

# Services and Helpers
from services.odoo_client import odoo
from services.odoo_helpers import post_chatter_note, update_onboarding_stage
from services.mailer import send_email_with_attachments
from services.utils import get_client_ip, parse_user_agent
from sync_versions import sync_versions_to_odoo, get_current_version
from odoo_onboard import create_onboarding_record

# ============================================================================
# CONFIGURATION & ENVIRONMENT VARIABLES
# ============================================================================
API_BASE_URL = os.getenv("BASE_URL", "https://brinabiopayg-api-dev.onrender.com").rstrip("/")
API_KEY = os.getenv("BRINABIOPAYG_API_KEY", "")
CLIENT_MAP_FILE = os.getenv("CLIENT_MAP_FILE", "client_map.json")
UNDER_MAINTENANCE = os.getenv("UNDER_MAINTENANCE", "0") == "1"

# ============================================================================
# Directory Paths
# ============================================================================
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
VERSION_FILE_PATH = os.path.join(BASE_DIR, "version.json")
DATA_DIR = "/var/data"
EVENT_DIR = os.path.join(DATA_DIR, "event_deposit")
LOG_DIR = os.path.join(DATA_DIR, "log_deposit")
ONBOARD_DIR = os.path.join(DATA_DIR, "onboard", "submissions")

for path in [EVENT_DIR, LOG_DIR, ONBOARD_DIR]:
    os.makedirs(path, exist_ok=True)


logger = logging.getLogger(__name__)

############################################################################
# Base URL for API callbacks and webhooks (defaults to Dev if not specified)
############################################################################

def sync_odoo_webhook_url():
    """Finds the Server Action via its External ID and updates its webhook URL."""
    try:
        print("[WEBHOOK SYNC] Starting webhook URL synchronization...", flush=True)
        # 1. Resolve External ID to database ID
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
            print(
                "[WEBHOOK SYNC WARNING] Could not find Server Action with External ID "
                "'studio_customization.payg_send_submission_email'",
                flush=True
            )
            return

        action_id = data_records[0]["res_id"]
        target_webhook_url = f"{API_BASE_URL.rstrip('/')}/api/v1/email/send-submission-review"

        # 2. Update the webhook_url field on ir.actions.server
        odoo.execute_kw(
            "ir.actions.server",
            "write",
            [[action_id], {
                "webhook_url": target_webhook_url
            }]
        )
        print(f"[WEBHOOK SYNC SUCCESS] Updated Action #{action_id} URL to: {target_webhook_url}", flush=True)

    except Exception as e:
        print(f"[WEBHOOK SYNC ERROR] Failed to update Odoo webhook URL: {e}", flush=True)


##################################
# Single, unified Lifespan handler
##################################

@asynccontextmanager
async def lifespan(app: FastAPI):
    # 1. Run webhook URL synchronization
    sync_odoo_webhook_url()

    # 2. Sync version to Odoo
    app.state.current_version_id = False
    try:
        print("[STARTUP] Running Odoo version sync...", flush=True)
        app.state.current_version = sync_versions_to_odoo()
    except Exception as e:
        print(f"[STARTUP] Version sync failed: {e}", flush=True)
        app.state.current_version = get_current_version()

    # 3. Resolve version record ID in Odoo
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
                print(f"[STARTUP] Active version ID resolved to: {app.state.current_version_id}", flush=True)
            else:
                print(f"[STARTUP] Warning: No record found in x_payg_version for {app.state.current_version}", flush=True)
    except Exception as e:
        print(f"[STARTUP] Could not resolve version record ID: {e}", flush=True)

    yield


# Initialize FastAPI with the unified lifespan handler
app = FastAPI(lifespan=lifespan)

templates = Jinja2Templates(directory="templates")
jinja_env = templates.env

# Read the HTML template once at startup - UNDER MAINTENANCE
with open("templates/maintenance.html", "r") as f:
    MAINTENANCE_HTML = f.read()


@app.middleware("http")
async def maintenance_middleware(request: Request, call_next):
    if UNDER_MAINTENANCE == "1":
        # Whitelist health checks so container monitors don't panic
        if request.url.path in ["/health", "/ping"] or request.url.path.startswith("/static/"):
            return await call_next(request)

        return HTMLResponse(
            content=MAINTENANCE_HTML,
            status_code=503,
            headers={
                "Retry-After": "1800",
                "Cache-Control": "no-store"
            }
        )

    return await call_next(request)


# Ensure absolute path to version.json in project root
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
VERSION_FILE_PATH = os.path.join(BASE_DIR, "version.json")


@app.get("/version.json")
async def get_version_json():
    if os.path.exists(VERSION_FILE_PATH):
        return FileResponse(VERSION_FILE_PATH, media_type="application/json")
    return JSONResponse(content=[], status_code=200)





# Load "static" directory
app.mount(
    "/static",
    StaticFiles(directory="static"),
    name="static"
)


# Load clients for on-boarding from client_map.json
@app.get("/onboard/{client_code}")
async def onboard_form(
    request: Request,
    client_code: str
):
    with open(CLIENT_MAP_FILE) as f:
        client_map = json.load(f)

    client_info = client_map.get(client_code)

    if not client_info:
        raise HTTPException(
            status_code=404,
            detail="Unknown onboarding code"
        )

    template_name = client_info["template"]

    # --- DYNAMIC SECTION RESOLUTION START ---
    with open("section_catalog.json") as f:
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
    # --- DYNAMIC SECTION RESOLUTION END ---

    print("Client Code:", client_code, flush=True)
    print("Client ID:", client_info["client_id"], flush=True)
    print("Company Name:", client_info["company_name"], flush=True)
    print("Logo:", client_info["logo"], flush=True)
    print("Template:", client_info["template"], flush=True)
    print("Active:", client_info["active"], flush=True)
    print("Form Sections:", form_sections, flush=True)
    
    return templates.TemplateResponse(
        request=request,
        name=template_name,
        context={
            "client_code": client_code,
            "client_id": client_info["client_id"],
            "company_name": client_info["company_name"],
            "logo": client_info["logo"],
            "active": client_info["active"],
            "form_sections": form_sections,
            "version": request.app.state.current_version
        }
    )


# On-boarding Receipt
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
    with open("./static/images/BrinaBioPAYG.png", "rb") as f:
        bbpayg_logo = base64.b64encode(f.read()).decode("utf-8")

    with open("./static/images/BrinaMedical.png", "rb") as f:
        brina_logo = base64.b64encode(f.read()).decode("utf-8")
        
    ip_address = request.client.host
    user_agent_raw = request.headers.get("user-agent", "")
    user_agent = parse_user_agent(user_agent_raw)
    
    return templates.TemplateResponse(
        request=request,
        name="brinapayg_onboard_receipt.html",
        context={
            "submission_reference": submission_reference,
            "company_name": company_name,
            "submitted_by": submitted_by,
            "version": version,
            "submitted_timestamp": submitted_timestamp,
            "ip_address": ip_address,
            "user_agent": user_agent,
            "active": active,
            "header_logo": bbpayg_logo,
            "footer_logo": brina_logo
        }
    )


# Create receipt PDF
@app.post("/generate-receipt-pdf")
async def receipt_pdf(request: Request):
    data = await request.json()
    ip_address = request.client.host
    user_agent_raw = request.headers.get("user-agent", "")
    user_agent = parse_user_agent(user_agent_raw)

    with open("./static/images/BrinaBioPAYG.png", "rb") as f:
        bbpayg_logo = base64.b64encode(f.read()).decode("utf-8")

    with open("./static/images/BrinaMedical.png", "rb") as f:
        brina_logo = base64.b64encode(f.read()).decode("utf-8")
    
    html_content = templates.get_template(
        "brinapayg_onboard_receipt.html"
    ).render(
        submission_reference=data["submission_reference"],
        company_name=data["company_name"],
        submitted_by=data["submitted_by"],
        version=data["version"],
        submitted_timestamp=data["submitted_timestamp"],
        active=data["active_value"],
        ip_address=ip_address,
        user_agent=user_agent,
        header_logo=bbpayg_logo,
        footer_logo=brina_logo
    )

    pdf = HTML(string=html_content).write_pdf(zoom=0.8)
    print("Receipt HTML rendered successfully", flush=True)

    pdf_base64 = base64.b64encode(pdf).decode("utf-8")
    
    filename = (
        f"PAYG_Submission_Receipt_"
        f"{data['submission_reference']}.pdf"
    )
    
    return {
        "success": True,
        "submission_reference": data["submission_reference"],
        "filename": filename,
        "pdf_base64": pdf_base64
    }


def parse_user_agent(user_agent: str) -> str:
    browser = "Unknown Browser"
    operating_system = "Unknown OS"

    if "Edg/" in user_agent:
        browser = "Microsoft Edge"
    elif "Chrome/" in user_agent:
        browser = "Google Chrome"
    elif "Firefox/" in user_agent:
        browser = "Mozilla Firefox"
    elif "Safari/" in user_agent and "Chrome/" not in user_agent:
        browser = "Safari"

    if "Windows NT 10.0" in user_agent:
        operating_system = "Windows 10/11"
    elif "Android" in user_agent:
        operating_system = "Android"
    elif "iPhone" in user_agent:
        operating_system = "iPhone"
    elif "iPad" in user_agent:
        operating_system = "iPad"
    elif "Mac OS X" in user_agent:
        operating_system = "macOS"

    return f"{browser} on {operating_system}"


# Define deposit and onboarding directories
EVENT_DIR = "/var/data/event_deposit"
os.makedirs(EVENT_DIR, exist_ok=True)

LOG_DIR = "/var/data/log_deposit"
os.makedirs(LOG_DIR, exist_ok=True)

ONBOARD_DIR = "/var/data/onboard"
os.makedirs(ONBOARD_DIR, exist_ok=True)

ONBOARDSub_DIR = "/var/data/onboard/submissions"
os.makedirs(ONBOARDSub_DIR, exist_ok=True)

ODOOReceipt_DIR = "/var/data/onboard/odoo_receipts"
os.makedirs(ODOOReceipt_DIR, exist_ok=True)


# Testing endpoints
@app.get("/")
def root():
    return {"status": "ok", "message": "BrinaBio PAYG API running"}


@app.get("/onboard")
async def onboard_status():
    return {
        "status": "ok",
        "message": "Onboarding endpoint ready"
    }


# App definitions
@app.post("/onboard")
async def onboard_submit(request: Request):
    payload = await request.json()

    payload["x_ip_address"] = request.client.host
    payload["x_user_agent"] = parse_user_agent(
        request.headers.get("user-agent", "")
    )

    submission_reference = payload.get("x_submit_reference")

    if not submission_reference:
        return {
            "success": False,
            "message": "Submission reference missing."
        }

    file_name = os.path.join(ONBOARDSub_DIR, f"{submission_reference}.json")
    print(f"Writing file: {file_name}", flush=True)
    
    with open(file_name, "w", encoding="utf-8") as file:
        json.dump(payload, file, indent=4)
        
    odoo_record_id = create_onboarding_record(payload)

    print(f"Odoo Record Created: {odoo_record_id}", flush=True)
    
    return {
        "success": True,
        "submission_reference": payload["x_submit_reference"],
        "odoo_record_id": odoo_record_id
    }


@app.post("/event")
async def receive_event(request: Request):
    auth_header = request.headers.get("Authorization")
    if auth_header != f"Bearer {API_KEY}":
        raise HTTPException(status_code=401, detail="Unauthorized")

    try:
        payload = await request.json()

        timestamp = datetime.utcnow().strftime("%Y%m%dT%H%M%S")
        rand = random.randint(10000, 99999)
        filename = f"event_{timestamp}_{rand}.tmp"
        filepath = os.path.join(EVENT_DIR, filename)

        with open(filepath, "w") as f:
            json.dump(payload, f)

        return {"status": "success", "file": filename}

    except Exception as e:
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": str(e)}
        )


@app.post("/log")
async def receive_log(request: Request):
    auth_header = request.headers.get("Authorization")
    if auth_header != f"Bearer {API_KEY}":
        raise HTTPException(status_code=401, detail="Unauthorized")

    try:
        payload = await request.json()

        timestamp = datetime.utcnow().strftime("%Y%m%dT%H%M%S")
        rand = random.randint(10000, 99999)
        filename = f"logdump_{timestamp}_{rand}.tmp"
        filepath = os.path.join(LOG_DIR, filename)

        with open(filepath, "w") as f:
            json.dump(payload, f)

        return {"status": "success", "file": filename}

    except Exception as e:
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": str(e)}
        )


##########################
#  PAYG CONFIRMATION EMAIL
##########################

def generate_email_pdf(email_html: str, logo1_b64: str, logo2_b64: str, logo3_b64: str) -> str:
    """Replaces CID tags with Base64 URIs and renders the email cleanly to PDF."""
    pdf_html = email_html.replace(
        'src="cid:brinabio_logo"', f'src="data:image/png;base64,{logo1_b64}"'
    ).replace(
        'src="cid:brina_medical_logo"', f'src="data:image/png;base64,{logo2_b64}"'
    ).replace(
        'src="cid:payg_sign"', f'src="data:image/png;base64,{logo3_b64}"'
    )

    pdf_style = """
    <style>
        @page {
            size: A4 portrait;
            margin: 12mm 15mm;
        }
    </style>
    """

    if "</head>" in pdf_html:
        pdf_html = pdf_html.replace("</head>", f"{pdf_style}</head>")
    else:
        pdf_html = f"{pdf_style}{pdf_html}"

    pdf_bytes = weasyprint.HTML(string=pdf_html).write_pdf()
    return base64.b64encode(pdf_bytes).decode("utf-8")


@app.post("/api/v1/email/send-submission-review")
async def send_submission_review(request: Request):
    try:
        body = await request.json()
    except Exception:
        body = {}

    print(f"\n[ODOO WEBHOOK RECEIVED] Processing payload: {body}", flush=True)

    # 1. Get record identifier from webhook payload
    rec_id = body.get("id") or body.get("_id")
    ref = body.get("x_name")

    if not rec_id and not ref:
        raise HTTPException(
            status_code=400,
            detail="Payload must include 'id' or 'x_name'."
        )

    # 2. Query Odoo for details and binary PDF
    fields_to_read = [
        "id",
        "x_name",
        "x_company_name",
        "x_submitted_by_name",
        "x_submitter_type_value",
        "x_submitted_timestamp",
        "x_primary_contact_name",
        "x_primary_contact_email",
        "x_secondary_contact_email",
        "x_submission_receipt_pdf",
        "x_submission_receipt_filename",
        "x_submission_report_pdf",
        "x_submission_report_filename",
    ]

    if rec_id:
        records = odoo.execute_kw(
            "x_payg_onboarding",
            "read",
            [[int(rec_id)]],
            {"fields": fields_to_read}
        )
    else:
        records = odoo.execute_kw(
            "x_payg_onboarding",
            "search_read",
            [[["x_name", "=", str(ref).strip()]]],
            {"fields": fields_to_read, "limit": 1}
        )

    if not records:
        raise HTTPException(status_code=404, detail="Record not found in Odoo.")

    rec = records[0]
    odoo_id = rec["id"]
    submission_reference = rec.get("x_name") or str(odoo_id)
    company_name = rec.get("x_company_name") or "N/A"
    
    # Submitter & Contact details
    submitted_by_name = rec.get("x_submitted_by_name") or "Client"
    submitter_type = rec.get("x_submitter_type_value") or "Primary Contact"
    submitted_by = f"{submitted_by_name} ({submitter_type})"
    submitted_timestamp = rec.get("x_submitted_timestamp") or ""
    
    primary_contact_name = rec.get("x_primary_contact_name") or submitted_by_name
    primary_email = (rec.get("x_primary_contact_email") or "").strip()
    secondary_email = (rec.get("x_secondary_contact_email") or "").strip() or None
    
    # 3. Mandatory Validations
    if not primary_email:
        raise HTTPException(status_code=400, detail="Missing required recipient email (x_primary_contact_email).")

    receipt_pdf_base64 = rec.get("x_submission_receipt_pdf")
    if not receipt_pdf_base64:
        raise HTTPException(status_code=400, detail="Missing mandatory receipt PDF (x_submission_receipt_pdf).")

    report_pdf_base64 = rec.get("x_submission_report_pdf")
    if not report_pdf_base64:
        raise HTTPException(status_code=400, detail="Missing mandatory report PDF (x_submission_report_pdf).")
    
    # 4. Decode Receipt PDF
    if isinstance(receipt_pdf_base64, bytes):
        receipt_pdf_bytes = base64.b64decode(receipt_pdf_base64)
    else:
        receipt_pdf_bytes = base64.b64decode(receipt_pdf_base64.encode("utf-8"))

    receipt_filename = rec.get("x_submission_receipt_filename") or f"Submission_Receipt_{submission_reference}.pdf"
    
    # 5. Decode Report PDF
    if isinstance(report_pdf_base64, bytes):
        report_pdf_bytes = base64.b64decode(report_pdf_base64)
    else:
        report_pdf_bytes = base64.b64decode(report_pdf_base64.encode("utf-8"))
    
    report_filename = rec.get("x_submission_report_filename") or f"Submission_Report_{submission_reference}.pdf"

    print(f"\n[FETCHED RECORD DETAILS]", flush=True)
    print(f"ID:                  {odoo_id}", flush=True)
    print(f"Reference:           {submission_reference}", flush=True)
    print(f"Company:             {company_name}", flush=True)
    print(f"Primary Contact:     {primary_contact_name}", flush=True)
    print(f"Primary Recipient:   {primary_email}", flush=True)
    print(f"Secondary Recipient: {secondary_email or 'None'}", flush=True)
    print(f"Submitted By:        {submitted_by}", flush=True)
    print(f"Timestamp:           {submitted_timestamp}", flush=True)
    print(f"Receipt PDF:         {receipt_filename} ({len(receipt_pdf_bytes):,} bytes)", flush=True)
    if report_pdf_bytes:
        print(f"Report PDF:          {report_filename} ({len(report_pdf_bytes):,} bytes)", flush=True)

    # 6. Write confirmation back to Odoo Chatter
    chatter_body = (
        f"<b>FastAPI Worker:</b> Data retrieved successfully.<br/>"
        f"<b>Recipient:</b> {primary_email}<br/>"
        f"<b>Attached Receipt:</b> {receipt_filename} ({len(receipt_pdf_bytes):,} bytes)<br/>"
        f"<b>Attached Report:</b> {report_filename} ({len(report_pdf_bytes):,} bytes)<br/>"
    )

    try:
        odoo.execute_kw(
            "x_payg_onboarding",
            "message_post",
            [[odoo_id]],
            {
                "body": chatter_body,
                "message_type": "comment",
                "subtype_xmlid": "mail.mt_note",
                "body_is_html": True
            }
        )
    except Exception as chat_err:
        print(f"Note: Could not post to chatter: {chat_err}", flush=True)

    # 7. Read Logos and Define Attachments
    with open("static/images/BrinaBioPAYG.png", "rb") as f:
        bbpayg_logo_b64 = base64.b64encode(f.read()).decode("utf-8")

    with open("static/images/BrinaMedical.png", "rb") as f:
        brina_medical_b64 = base64.b64encode(f.read()).decode("utf-8")

    with open("static/images/PAYG_On-boarding_Team_Signature.png", "rb") as f:
        payg_sign_b64 = base64.b64encode(f.read()).decode("utf-8")

    attachments = [
        # --- Downloadable PDF Attachments ---
        {
            "filename": receipt_filename,
            "content_bytes_b64": receipt_pdf_base64,
            "content_type": "application/pdf",
            "is_inline": False
        },
        {
            "filename": report_filename,
            "content_bytes_b64": report_pdf_base64,
            "content_type": "application/pdf",
            "is_inline": False
        },
        # --- Header Logo (Inline) ---
        {
            "filename": "BrinaBioPAYG.png",
            "content_bytes_b64": bbpayg_logo_b64,
            "content_type": "image/png",
            "is_inline": True,
            "content_id": "brinabio_logo"
        },
        # --- Footer Logo (Inline) ---
        {
            "filename": "BrinaMedical.png",
            "content_bytes_b64": brina_medical_b64,
            "content_type": "image/png",
            "is_inline": True,
            "content_id": "brina_medical_logo"
        },
        # --- Signature Logo (Inline) ---
        {
            "filename": "PAYG_On-boarding_Team_Signature.png",
            "content_bytes_b64": payg_sign_b64,
            "content_type": "image/png",
            "is_inline": True,
            "content_id": "payg_sign"
        }
    ]


    # -------------------------------------------------------------
    # 1. Close any older open comms records for this onboarding record
    #    (Optional safety: ensures only the latest email has an active link)
    # -------------------------------------------------------------
    try:
        old_comms = odoo.execute_kw(
            "x_payg_onboarding_comm",
            "search",
            [[
                ("x_onboarding_id", "=", odoo_id),
                ("x_comm_type", "=", "submission_review"),
                ("x_open", "=", True)
            ]]
        )
        if old_comms:
            odoo.execute_kw(
                "x_payg_onboarding_comm",
                "write",
                [old_comms, {
                    "x_open": False,
                    "x_close_reason": "superseded_by_new_email"
                }]
            )
    except Exception as e:
        print(f"[COMMS WARN] Could not supersede older comms: {e}", flush=True)
    
    # -------------------------------------------------------------
    # 2. Generate secure token & build action URLs
    # -------------------------------------------------------------
    comm_token = secrets.token_urlsafe(32)
    
    # Ensure BASE_URL has no trailing slash
    base_url = os.getenv("BASE_URL", "https://your-app.onrender.com").rstrip("/")
    
    url_confirm = f"{base_url}/api/v1/comm/feedback?token={comm_token}&action=confirm"
    url_changes = f"{base_url}/api/v1/comm/feedback?token={comm_token}&action=changes"
    url_question = f"{base_url}/api/v1/comm/feedback?token={comm_token}&action=question"
    
    # -------------------------------------------------------------
    # 3. Create the row in x_payg_onboarding_comm
    # -------------------------------------------------------------
    now_utc_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    # Format recipient string: "primary@abc.com" or "primary@abc.com | secondary@abc.com"
    recipient_display = f"{primary_email} | {secondary_email}" if secondary_email else primary_email

    
    comm_record_id = odoo.execute_kw(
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
    print(f"[COMMS] Created comms record #{comm_record_id} (token={comm_token[:8]}...)", flush=True)
    
    # -------------------------------------------------------------
    # 4. Pass the action URLs into your template render context
    # -------------------------------------------------------------
    print(f"[DEBUG URLS] Confirm URL: {url_confirm}", flush=True)
    print(f"[DEBUG URLS] Amend URL:   {url_changes}", flush=True)
    print(f"[DEBUG URLS] Question URL: {url_question}", flush=True)
        
    # 8. Render HTML Email using the Jinja2 template
    template = jinja_env.get_template("email_payg_client_submission.html")
    base_url = API_BASE_URL.rstrip("/")

    email_context = {
        "base_url": base_url,
        "company_name": company_name,
        "primary_contact_name": primary_contact_name,
        "primary_email": primary_email,
        "secondary_email": secondary_email,
        "submitted_by": submitted_by,
        "submitted_by_name": submitted_by_name,
        "submitter_type": submitter_type,
        "submitted_timestamp": submitted_timestamp,
        "submission_reference": submission_reference,
        "receipt_filename": receipt_filename,
        "report_filename": report_filename,
        "url_confirm": url_confirm,
        "url_amend": url_changes,
        "url_question": url_question,
    }

    email_html = template.render(**email_context)
    email_subject = f"PAYG Onboarding Submission Confirmation - {company_name} ({submission_reference})"

    # 9. Dispatch via services/mailer.py
    print(f"\n[DISPATCHING EMAIL VIA MAILER]", flush=True)
    print(f"To: {primary_email}", flush=True)
    print(f"Cc: {secondary_email or 'None'}", flush=True)
    print(f"Attachments: {receipt_filename}, {report_filename}", flush=True)

    send_result = send_email_with_attachments(
        to_email=primary_email,
        subject=email_subject,
        html_content=email_html,
        attachments=attachments,
        cc_email=secondary_email
    )

    if not send_result.get("success"):
        error_msg = send_result.get("error", "Unknown email dispatch error")
        print(f"[EMAIL SEND ERROR] {error_msg}", flush=True)
        raise HTTPException(status_code=500, detail=f"Failed to dispatch email: {error_msg}")

    print("[EMAIL DISPATCHED SUCCESSFULLY]", flush=True)

    # 10. Generate PDF snapshot of the sent email
    email_pdf_filename = f"Email_Dispatched_{submission_reference}.pdf"
    email_pdf_b64 = generate_email_pdf(email_html, bbpayg_logo_b64, brina_medical_b64, payg_sign_b64)
    
    # 11. Post to Odoo Chatter with the PDF attached
    chatter_body = (
        f"<p><b>PAYG Automated Mailer:</b> Confirmation email dispatched via M365.</p>"
        f"<ul>"
        f"<li><b>From:</b> PAYG On-boarding Team &lt;noreply@brinamedical.com&gt;</li>"
        f"<li><b>To:</b> {primary_email}</li>"
    )
    if secondary_email:
        chatter_body += f"<li><b>Cc:</b> {secondary_email}</li>"
    chatter_body += (
        f"<li><b>Client Attachments:</b> <i>{receipt_filename}</i>, <i>{report_filename}</i></li>"
        f"<li><b>Email Snapshot:</b> Attached below (<i>{email_pdf_filename}</i>)</li>"
        f"</ul>"
    )

    try:
        # A. Create the attachment in Odoo using 'raw' (required for SaaS-19.3+)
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

        # B. Post the note with the attachment linked to Chatter
        odoo.execute_kw(
            "x_payg_onboarding",
            "message_post",
            [[odoo_id]],
            {
                "body": chatter_body,
                "body_is_html": True,
                "message_type": "comment",
                "subtype_xmlid": "mail.mt_note",
                "attachment_ids": [attachment_id]
            }
        )
        print(f"[ODOO CHATTER] Dispatched note with email PDF attachment #{attachment_id}", flush=True)
    except Exception as chat_err:
        print(f"Note: Could not post to chatter/attachment: {chat_err}", flush=True)

    # ------------------------------------------------------------------------------------
    # STEP 12: Update Stage on x_payg_onboarding & Write to Audit Log (Lookup x_order = 30)
    # ------------------------------------------------------------------------------------
    try:
        # 1. Search for the stage where x_order = 30
        stage_records = odoo.execute_kw(
            "x_payg_onboarding_stages",
            "search_read",
            [[["x_order", "=", 30]]],
            {"limit": 1}
        )
        if stage_records:
            target_stage_id = stage_records[0]["id"]
            target_stage_name = stage_records[0]["x_name"]

            # 1A. Update the parent record with this Many2one ID
            odoo.execute_kw(
                "x_payg_onboarding",
                "write",
                [[odoo_id], {
                    "x_stage_id": target_stage_id
                }]
            )

            print(f"[ODOO STAGE] Successfully advanced record #{odoo_id} to Stage ID {target_stage_id} (order 30)", flush=True)
        
            # 2. Record the audit entry in x_payg_onboarding_log
            odoo.execute_kw(
                "x_payg_onboarding_log",
                "create",
                [{
                    "x_onboarding_id": odoo_id,
                    "x_stage_id": target_stage_id,
                    "x_name": f"Stage: '{target_stage_name}' - {submission_reference}",
                    "x_action": f"Submission Email Dispatched to {primary_email}",
                    "x_notes": f"Dispatched to {primary_email} with {receipt_filename} and {report_filename} attached."
                }]
            )

            print(f"[ODOO LOG] Stage updated and dispatch logged for Onboarding #{odoo_id}", flush=True)
        else:
            print("[ODOO STAGE WARNING] No stage found in x_payg_onboarding_stages with x_order = 30", flush=True)

    except Exception as stage_log_err:
        print(f"[ODOO ERROR] Failed to update stage or write to audit log: {stage_log_err}", flush=True)

    # -----------------------------------------------------------------
    # Return endpoint response
    # -----------------------------------------------------------------
    return {
        "status": "success",
        "reference": submission_reference,
        "recipient": primary_email,
        "cc": secondary_email,
        "attachments": [receipt_filename, report_filename]
    }

# -------------------------------------------------------------------------
# Helper: Branded HTML response wrapper
# -------------------------------------------------------------------------
def render_feedback_html(title: str, heading: str, message: str, badge_color: str = "#16a34a", icon: str = "✓"):
    return f"""
    <!DOCTYPE html>
    <html lang="en">
    <head>
      <meta charset="UTF-8">
      <meta name="viewport" content="width=device-width, initial-scale=1.0">
      <title>{title}</title>
      <style>
        body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; background-color: #f3f4f6; margin: 0; padding: 40px 16px; display: flex; justify-content: center; }}
        .card {{ background: #ffffff; border-radius: 12px; max-width: 520px; width: 100%; padding: 36px 28px; box-shadow: 0 4px 12px rgba(0,0,0,0.06); text-align: center; }}
        .badge {{ width: 56px; height: 56px; line-height: 56px; border-radius: 50%; background-color: {badge_color}; color: #ffffff; font-size: 26px; margin: 0 auto 20px auto; font-weight: bold; }}
        h1 {{ font-size: 22px; color: #111827; margin: 0 0 12px 0; }}
        p {{ font-size: 15px; color: #4b5563; line-height: 1.5; margin: 0 0 20px 0; }}
        .footer {{ font-size: 12px; color: #9ca3af; margin-top: 24px; border-top: 1px solid #f3f4f6; padding-top: 16px; }}
        textarea {{ width: 100%; box-sizing: border-box; padding: 12px; border: 1px solid #d1d5db; border-radius: 8px; font-size: 14px; font-family: inherit; resize: vertical; min-height: 110px; margin-bottom: 16px; }}
        button {{ background-color: #111827; color: #ffffff; border: none; padding: 12px 24px; font-size: 14px; font-weight: bold; border-radius: 6px; cursor: pointer; width: 100%; }}
        button:hover {{ background-color: #374151; }}
      </style>
    </head>
    <body>
      <div class="card">
        <div class="badge">{icon}</div>
        <h1>{heading}</h1>
        {message}
        <div class="footer">PAYG Onboarding &bull; Secure Feedback System</div>
      </div>
    </body>
    </html>
    """


# -------------------------------------------------------------------------
# GET: Handle button click from email
# -------------------------------------------------------------------------
@app.get("/api/v1/comm/feedback", response_class=HTMLResponse)
def handle_comm_feedback_get(token: str, action: str):
    # 1. Fetch comms record by token
    comms = odoo.execute_kw(
        "x_payg_onboarding_comm",
        "search_read",
        [[("x_token", "=", token)]],
        {"fields": ["id", "x_open", "x_onboarding_id", "x_response_action", "x_response_timestamp"], "limit": 1}
    )

    if not comms:
        return render_feedback_html(
            title="Link Not Found",
            heading="Invalid Verification Link",
            message="<p>This verification link is invalid or has expired.</p>",
            badge_color="#dc2626",
            icon="✕"
        )

    comm = comms[0]
    comm_id = comm["id"]
    onboarding_id = comm["x_onboarding_id"][0] if isinstance(comm["x_onboarding_id"], (list, tuple)) else comm["x_onboarding_id"]

    # 2. Replay Protection: has it already been answered?
    if not comm.get("x_open"):
        prior_action = comm.get("x_response_action") or "response"
        return render_feedback_html(
            title="Response Already Recorded",
            heading="Response Already Submitted",
            message=f"<p>We already received a <strong>{prior_action.title()}</strong> response for this onboarding record. Thank you!</p>",
            badge_color="#2563eb",
            icon="ℹ"
        )

    now_utc_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    # 3. Handle 'confirm' action immediately
    if action == "confirm":
        # Close comm record
        odoo.execute_kw(
            "x_payg_onboarding_comm",
            "write",
            [[comm_id], {
                "x_open": False,
                "x_response_action": "Submission Confirm",
                "x_response_timestamp": now_utc_str,
                "x_close_reason": "client_confirmed",
            }]
        )

        # Post confirmation note to Chatter
        chatter_body = (
            "<p><strong>[Client Feedback: Confirmed]</strong><br/>"
            f"The client verified and confirmed their submission details via the email review link at {now_utc_str} UTC.</p>"
        )
        odoo.execute_kw(
            "x_payg_onboarding",
            "message_post",
            [[onboarding_id]],
            {"body": chatter_body, "message_type": "comment", "subtype_xmlid": "mail.mt_note"}
        )

        return render_feedback_html(
            title="Details Confirmed",
            heading="Submission Details Confirmed",
            message="<p>Thank you! Your verification has been recorded and our onboarding team has been notified.</p>",
            badge_color="#16a34a",
            icon="✓"
        )

    # 4. Handle 'changes' or 'question' -> present a note input form
    is_change = (action == "changes")
    form_heading = "Request Submission Changes" if is_change else "Have a Question?"
    form_prompt = (
        "Please specify what changes you would like to request:"
        if is_change else
        "Please enter your question below:"
    )

    form_html = f"""
    <p>{form_prompt}</p>
    <form method="POST" action="/api/v1/comm/feedback">
      <input type="hidden" name="token" value="{token}">
      <input type="hidden" name="action" value="{action}">
      <textarea name="notes" placeholder="Enter your comments here..." required></textarea>
      <button type="submit">Submit Feedback</button>
    </form>
    """

    return render_feedback_html(
        title=form_heading,
        heading=form_heading,
        message=form_html,
        badge_color="#ea580c" if is_change else "#2563eb",
        icon="✎" if is_change else "?"
    )


# -------------------------------------------------------------------------
# POST: Handle submitted notes for changes/questions
# -------------------------------------------------------------------------
@app.post("/api/v1/comm/feedback", response_class=HTMLResponse)
def handle_comm_feedback_post(token: str = Form(...), action: str = Form(...), notes: str = Form(...)):
    comms = odoo.execute_kw(
        "x_payg_onboarding_comm",
        "search_read",
        [[("x_token", "=", token)]],
        {"fields": ["id", "x_open", "x_onboarding_id"], "limit": 1}
    )

    if not comms:
        return render_feedback_html(
            title="Error",
            heading="Invalid Token",
            message="<p>Could not locate the communication record.</p>",
            badge_color="#dc2626",
            icon="✕"
        )

    comm = comms[0]
    comm_id = comm["id"]
    onboarding_id = comm["x_onboarding_id"][0] if isinstance(comm["x_onboarding_id"], (list, tuple)) else comm["x_onboarding_id"]

    if not comm.get("x_open"):
        return render_feedback_html(
            title="Already Submitted",
            heading="Response Already Submitted",
            message="<p>Your response for this review was already logged.</p>",
            badge_color="#2563eb",
            icon="ℹ"
        )

    now_utc_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    # Close comms record with notes
    odoo.execute_kw(
        "x_payg_onboarding_comm",
        "write",
        [[comm_id], {
            "x_open": False,
            "x_response_action": action,
            "x_response_notes": notes.strip(),
            "x_response_timestamp": now_utc_str,
            "x_close_reason": "client_response_with_notes",
        }]
    )

    # Post message with notes directly into Chatter
    action_label = "Change Request" if action == "changes" else "Client Question"
    chatter_body = (
        f"<strong>[Client Feedback: {action_label}]</strong><br/>"
        f"<strong>Notes:</strong><br/>"
        f"<blockquote style='margin: 8px 0; padding: 8px 12px; background: #f9fafb; border-left: 3px solid #ea580c;'>"
        f"{notes.strip()}"
        f"</blockquote>"
        f"<em>Received via secure review link at {now_utc_str} UTC.</em>"
    )
    odoo.execute_kw(
        "x_payg_onboarding",
        "message_post",
        [[onboarding_id]],
        {"body": chatter_body, "message_type": "comment", "subtype_xmlid": "mail.mt_note"}
    )

    return render_feedback_html(
        title="Feedback Received",
        heading="Thank You",
        message="<p>Your notes have been submitted and attached directly to your onboarding file. Our team will review them promptly.</p>",
        badge_color="#16a34a",
        icon="✓"
    )

