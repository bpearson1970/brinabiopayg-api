# routers/email.py
import secrets
import json
import os

from datetime import datetime, timezone, timedelta
from fastapi import APIRouter, Request, HTTPException
from fastapi.templating import Jinja2Templates

from services.odoo_client import odoo
from services.odoo_helpers import (
    post_chatter_note,
    supersede_older_comms,
    run_stage_query,
)
from services.mailer import send_email_with_attachments
from services.utils import load_image_b64, generate_email_pdf
from services.odoo_helpers import count_onboarding_submissions
from utils.doc_helpers import get_email_branding_attachments
from core.config import API_BASE_URL, get_param, DAILY_EMAIL_ALERT_ADDRESS, BROKER_MAP_FILE

router = APIRouter(prefix="/api/v1/email", tags=["Email Workflows"])
templates = Jinja2Templates(directory="templates/email")
jinja_env = templates.env


##################################
# DAILY NOTIFICATION EMAIL
##################################
# The HTTP endpoint for the Webhook / Scheduler:
@router.post("/send-daily-notification", response_model=None)
async def daily_notification_email(request: Request):
    print(f"[DAILY DIGEST NOTIFICATION] Step 1: Starting Process", flush=True)

    now = datetime.now(timezone.utc)
    report_date = now.strftime("%A, %d %B %Y")

    # 1. Volume statistics based on time period
    submission_stage_order = get_param("onboarding", "submission_received_stage_order")
    cutoff_24hours = run_stage_query(
        base_table="x_payg_onboarding_log",
        stage_order=submission_stage_order,
        timeperiod=(now - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M:%S")
    )
    cutoff_7days = run_stage_query(
        base_table="x_payg_onboarding_log",
        stage_order=submission_stage_order,
        timeperiod=(now - timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S")
    )
    cutoff_1month = run_stage_query(
        base_table="x_payg_onboarding_log",
        stage_order=submission_stage_order,
        timeperiod=(now - timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S")
    )
    cutoff_inception = run_stage_query(
        base_table="x_payg_onboarding_log",
        stage_order=submission_stage_order
    )

    print(f"[DAILY DIGEST NOTIFICATION] Step 2: Fetching records", flush=True)
    # 2. Fetch all records received in the last 24 hours (including x_form_id)
    cutoff_24h_str = (now - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M:%S")
    domain = [("create_date", ">=", cutoff_24h_str)]
    fields = ["id", "x_name", "x_company_name", "create_date", "x_form_id"]

    records = odoo.execute_kw(
        "x_payg_onboarding",
        "search_read",
        [domain],
        {"fields": fields, "order": "create_date desc"}
    )

    attachments = get_email_branding_attachments()

    print(f"[DAILY DIGEST NOTIFICATION] Step 3: Formatting data", flush=True)
    # 3. Format create_date and extract x_form_id
    base_url = API_BASE_URL
    formatted_records = []
    for r in (records or []):
        raw_date = r.get("create_date")
        display_date = ""
        if raw_date:
            try:
                dt = datetime.strptime(raw_date, "%Y-%m-%d %H:%M:%S")
                display_date = dt.strftime("%d %b %Y %H:%M GMT")
            except Exception:
                display_date = str(raw_date)

        formatted_records.append({
            "id": r["id"],
            "reference": r.get("x_name", f"ONB-{r['id']}"),
            "company_name": r.get("x_company_name") or "N/A",
            "form_id": str(r.get("x_form_id") or "").strip(),
            "submission_time": display_date,
            "download_url": f"{base_url}/onboarding/{r['id']}/download"
        })

    digest_template = jinja_env.get_template("email_payg_submissions_daily_digest.html")

    # ------------------------------------------------------------------
    # Step 4: Dispatch Internal Master Daily Digest
    # ------------------------------------------------------------------
    internal_header_title = "BrinaBio PAYG Daily Onboarding Digest"
    internal_html = digest_template.render(
        base_url=base_url,
        report_date=report_date,
        records=formatted_records,
        total_today=len(formatted_records),
        email_header_title=internal_header_title,
        cutoff_24hours=cutoff_24hours,
        cutoff_7days=cutoff_7days,
        cutoff_1month=cutoff_1month,
        cutoff_inception=cutoff_inception,
        is_broker=False,
        broker_name=None,
    )

    internal_subject = f"{internal_header_title} - {report_date}"
    internal_recipient = DAILY_EMAIL_ALERT_ADDRESS

    print(f"[DAILY DIGEST NOTIFICATION] Sending Master Digest to {internal_recipient}", flush=True)
    send_result = send_email_with_attachments(
        to_email=internal_recipient,
        subject=internal_subject,
        html_content=internal_html,
        attachments=attachments,
    )

    if not send_result.get("success"):
        raise HTTPException(
            status_code=500,
            detail=f"Master Email dispatch failed: {send_result.get('error')}",
        )

    # ------------------------------------------------------------------
    # Step 5: Dispatch Broker-Specific Daily Digests
    # ------------------------------------------------------------------
    broker_results = []
    print(f"[BROKER DIGEST DEBUG] BROKER_MAP_FILE resolved to: '{BROKER_MAP_FILE}'", flush=True)
    if os.path.exists(BROKER_MAP_FILE):
        try:
            with open(BROKER_MAP_FILE, "r", encoding="utf-8") as bf:
                broker_map = json.load(bf)
            print(f"[BROKER DIGEST DEBUG] Loaded {len(broker_map)} broker entries from file.", flush=True)
        except Exception as e:
            print(f"[BROKER DIGEST ERROR] Failed to load {BROKER_MAP_FILE}: {e}", flush=True)
            broker_map = {}

        for broker_key, broker_cfg in broker_map.items():
            active_val = str(broker_cfg.get("active", "1")).strip()
            digest_val = str(broker_cfg.get("daily_digest", "0")).strip()
            broker_name = broker_cfg.get("broker_name", broker_key)
            recipients = broker_cfg.get("recipient_emails", [])
            allowed_forms = {str(fid).strip() for fid in broker_cfg.get("form_ids", []) if str(fid).strip()}

            print(
                f"[BROKER DIGEST DEBUG] Broker '{broker_name}': active={active_val}, daily_digest={digest_val}, "
                f"recipients={recipients}, allowed_forms={allowed_forms}",
                flush=True
            )

            if active_val != "1":
                print(f"[BROKER DIGEST DEBUG] Skipping '{broker_name}': active != '1'", flush=True)
                continue
            if digest_val != "1":
                print(f"[BROKER DIGEST DEBUG] Skipping '{broker_name}': daily_digest != '1'", flush=True)
                continue
            if not recipients:
                print(f"[BROKER DIGEST DEBUG] Skipping '{broker_name}': no recipient_emails defined", flush=True)
                continue
            if not allowed_forms:
                print(f"[BROKER DIGEST DEBUG] Skipping '{broker_name}': no form_ids defined", flush=True)
                continue

            # Log incoming form_ids in submissions to check for exact match
            incoming_forms = [rec["form_id"] for rec in formatted_records]
            print(f"[BROKER DIGEST DEBUG] Today's submission form_ids: {incoming_forms}", flush=True)

            broker_records = [
                rec for rec in formatted_records
                if rec["form_id"] in allowed_forms
            ]

            print(f"[BROKER DIGEST DEBUG] '{broker_name}' matched {len(broker_records)} records out of {len(formatted_records)}", flush=True)

            # Calculate 4 metric counts for this specific broker
            b_cutoff_24h = count_onboarding_submissions(
                form_ids=list(allowed_forms),
                since_datetime=(now - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M:%S")
            )
            b_cutoff_7d = count_onboarding_submissions(
                form_ids=list(allowed_forms),
                since_datetime=(now - timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S")
            )
            b_cutoff_30d = count_onboarding_submissions(
                form_ids=list(allowed_forms),
                since_datetime=(now - timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S")
            )
            b_cutoff_inception = count_onboarding_submissions(
                form_ids=list(allowed_forms)
            )

            broker_header_title = f"{broker_name} - Daily Onboarding Digest"
            broker_html = digest_template.render(
                base_url=base_url,
                report_date=report_date,
                records=broker_records,
                total_today=len(broker_records),
                email_header_title=broker_header_title,
                is_broker=True,
                broker_name=broker_name,
                cutoff_24hours=b_cutoff_24h,
                cutoff_7days=b_cutoff_7d,
                cutoff_1month=b_cutoff_30d,
                cutoff_inception=b_cutoff_inception,
            )
            broker_subject = f"BrinaBio PAYG Submissions Digest - {report_date}"

            to_addr = recipients[0] if isinstance(recipients, list) else recipients
            cc_addrs = recipients[1:] if isinstance(recipients, list) and len(recipients) > 1 else None

            print(f"[BROKER DIGEST] Sending to {broker_name} ({len(broker_records)} records) -> {to_addr} (CC: {cc_addrs})", flush=True)
            b_result = send_email_with_attachments(
                to_email=to_addr,
                subject=broker_subject,
                html_content=broker_html,
                attachments=attachments,
                cc_email=",".join(cc_addrs) if cc_addrs else None,
            )
            print(f"[BROKER DIGEST] Dispatch result for {broker_name}: {b_result}", flush=True)
            broker_results.append({
                "broker": broker_name,
                "sent": b_result.get("success", False),
                "count": len(broker_records)
            })
           
##################################
# SUBMISSION NOTIFICATION EMAIL
##################################
def send_notification_submission_email(onboarding_id: int = None, **kwargs):
    if not onboarding_id:
        raise HTTPException(
            status_code=400, detail="Must include 'onboarding_id' or 'x_name'."
        )
        
    notification_email = kwargs.get("notification_email")
    
    fields_to_read = [
        "id",
        "x_name",
        "x_company_name",
        "x_group_name",
        "x_submitted_timestamp",
        "x_submission_report_filename",
        "x_submission_report_pdf",
    ]

    domain = (
        [("id", "=", int(onboarding_id))]
    )

    records = odoo.execute_kw(
        "x_payg_onboarding",
        "search_read",
        [domain],
        {"fields": fields_to_read, "limit": 1},
    )
    if not records:
        raise HTTPException(status_code=404, detail="Record not found in Odoo.")

    rec = records[0]
    odoo_id = rec["id"]
    submission_reference = rec.get("x_name")
    company_name = rec.get("x_company_name")
    group_name = rec.get("x_group_name")
    submitted_timestamp = rec.get("x_submitted_timestamp")
    submission_filename = rec.get("x_submission_report_filename")
    submission_pdf_b64 = rec.get("x_submission_report_pdf")

    bbpayg_logo_b64 = load_image_b64("static/images/BrinaBioPAYG.png")
    brina_medical_b64 = load_image_b64("static/images/BrinaMedical.png")

    # volume statistics based on time period
    now = datetime.now(timezone.utc)
    
    cutoff_24hours = run_stage_query(base_table="x_payg_onboarding_log", stage_order=get_param("onboarding","submission_received_stage_order"),
        timeperiod = (now - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M:%S"))
    cutoff_7days = run_stage_query(base_table="x_payg_onboarding_log", stage_order=get_param("onboarding","submission_received_stage_order"),
        timeperiod = (now - timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S"))
    cutoff_1month = run_stage_query(base_table="x_payg_onboarding_log", stage_order=get_param("onboarding","submission_received_stage_order"),
        timeperiod = (now - timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S"))
    cutoff_inception = run_stage_query(base_table="x_payg_onboarding_log", stage_order=get_param("onboarding","submission_received_stage_order"))
    
    attachments = [
        {
            "filename": submission_filename,
            "content_bytes_b64": submission_pdf_b64,
            "content_type": "application/pdf",
            "is_inline": False,
        }
    ]

    # Merge with standard brand assets - logos and signature image
    attachments.extend(get_email_branding_attachments())

    # 4. Render Email Template
    email_html = jinja_env.get_template("email_payg_submission_notification.html").render(
        base_url=API_BASE_URL,
        company_name=company_name,
        group_name=group_name,
        submitted_timestamp=submitted_timestamp,
        submission_reference=submission_reference,
        email_header_title="We have received another BrinaBio PAYG Program Submission",
        cutoff_24hours=cutoff_24hours,
        cutoff_7days=cutoff_7days,
        cutoff_1month=cutoff_1month,
        cutoff_inception=cutoff_inception,
    )
    email_subject = f"Notification of Receipt PAYG Onboarding Submission - {company_name} ({submission_reference})"

    # 5. Dispatch email
    send_result = send_email_with_attachments(
        to_email=notification_email,
        subject=email_subject,
        html_content=email_html,
        attachments=attachments,
    )
    if not send_result.get("success"):
        raise HTTPException(
            status_code=500,
            detail=f"Email dispatch failed: {send_result.get('error')}",
        )

    return {
        "status": "success",
        "reference": submission_reference,
        "recipient": notification_email,
        "attachments": [submission_filename],
    }

##################################
# SUBMISSION CONFIRMATION EMAIL
##################################

# 1. The HTTP endpoint for the Webhook:
@router.post("/send-submission-review")
async def send_submission_review(request: Request):
    payload = await request.json()
    return send_submission_review_email_core(
        onboarding_id=payload.get("id") or payload.get("_id"),
        x_name=payload.get("x_name"),
        x_company_name=payload.get("x_company_name")
    )

# 2. The pure Python worker function for Auto and Manual Stage processing
def send_submission_review_email_core(onboarding_id: int = None, x_name: str = None, x_company_name: str = None):
    if not onboarding_id and not x_name:
        raise HTTPException(
            status_code=400, detail="Must include 'onboarding_id' or 'x_name'."
        )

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

    domain = (
        [("id", "=", int(onboarding_id))] if onboarding_id else [("x_name", "=", str(x_name).strip())]
    )

    records = odoo.execute_kw(
        "x_payg_onboarding",
        "search_read",
        [domain],
        {"fields": fields_to_read, "limit": 1},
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
        raise HTTPException(
            status_code=400, detail="Missing required recipient email."
        )

    receipt_pdf_b64 = rec.get("x_submission_receipt_pdf")
    report_pdf_b64 = rec.get("x_submission_report_pdf")
    if not receipt_pdf_b64:
        raise HTTPException(status_code=400, detail="Missing mandatory receipt PDF.")
    if not report_pdf_b64:
        raise HTTPException(status_code=400, detail="Missing mandatory report PDF.")

    receipt_filename = (
        rec.get("x_submission_receipt_filename")
        or f"Submission_Receipt_{submission_reference}.pdf"
    )
    report_filename = (
        rec.get("x_submission_report_filename")
        or f"Submission_Report_{submission_reference}.pdf"
    )

    submitted_by_name = rec.get("x_submitted_by_name") or "Client"
    submitter_type = rec.get("x_submitter_type_value") or "Primary Contact"
    submitted_by = f"{submitted_by_name} ({submitter_type})"
    submitted_timestamp = rec.get("x_submitted_timestamp") or ""
    primary_contact_name = rec.get("x_primary_contact_name") or submitted_by_name

    bbpayg_logo_b64 = load_image_b64("static/images/BrinaBioPAYG.png")
    brina_medical_b64 = load_image_b64("static/images/BrinaMedical.png")
    payg_sign_b64 = load_image_b64("static/images/PAYG_On-boarding_Team_Signature.png")

    attachments = [
        {
            "filename": receipt_filename,
            "content_bytes_b64": receipt_pdf_b64,
            "content_type": "application/pdf",
            "is_inline": False,
        },
        {
            "filename": report_filename,
            "content_bytes_b64": report_pdf_b64,
            "content_type": "application/pdf",
            "is_inline": False,
        },
    ]
    # Merge with standard brand assets - logos and signature image
    attachments.extend(get_email_branding_attachments())

    # 1. Close older comms records
    supersede_older_comms(odoo_id)

    # 2. Token & Feedback URLs
    comm_token = secrets.token_urlsafe(32)
    url_confirm = (
        f"{API_BASE_URL}/api/v1/comm/feedback?token={comm_token}&action=confirm"
    )
    url_changes = (
        f"{API_BASE_URL}/api/v1/comm/feedback?token={comm_token}&action=changes"
    )
    url_question = (
        f"{API_BASE_URL}/api/v1/comm/feedback?token={comm_token}&action=question"
    )

    # 3. Create comms record
    now_utc_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    recipient_display = (
        f"{primary_email} | {secondary_email}" if secondary_email else primary_email
    )

    odoo.execute_kw(
        "x_payg_onboarding_comm",
        "create",
        [
            {
                "x_name": f"Submission Review - {company_name}",
                "x_onboarding_id": odoo_id,
                "x_token": comm_token,
                "x_comm_type": "Submission Review",
                "x_recipient": recipient_display,
                "x_sent": now_utc_str,
                "x_open": True,
            }
        ],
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
        email_header_title="We have received your submission for the BrinaBio PAYG Program",
    )
    email_subject = f"PAYG Onboarding Submission Confirmation - {company_name} ({submission_reference})"

    # 5. Dispatch email
    send_result = send_email_with_attachments(
        to_email=primary_email,
        subject=email_subject,
        html_content=email_html,
        attachments=attachments,
        cc_email=secondary_email,
    )
    if not send_result.get("success"):
        raise HTTPException(
            status_code=500,
            detail=f"Email dispatch failed: {send_result.get('error')}",
        )

    # 6. Generate snapshot PDF & attach to Chatter
    email_pdf_filename = f"Email_Dispatched_{submission_reference}.pdf"
    email_pdf_b64 = generate_email_pdf(
        email_html, bbpayg_logo_b64, brina_medical_b64, payg_sign_b64
    )

    attachment_id = odoo.execute_kw(
        "ir.attachment",
        "create",
        [
            {
                "name": email_pdf_filename,
                "raw": email_pdf_b64,
                "res_model": "x_payg_onboarding",
                "res_id": odoo_id,
            }
        ],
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
    post_chatter_note(
        "x_payg_onboarding", odoo_id, chatter_body, attachment_ids=[attachment_id]
    )

    return {
        "status": "success",
        "reference": submission_reference,
        "recipient": primary_email,
        "cc": secondary_email,
        "attachments": [receipt_filename, report_filename],
    }
