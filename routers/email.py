# routers/email.py
import secrets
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
from utils.doc_helpers import get_email_branding_attachments
from core.config import API_BASE_URL, get_param, DAILY_EMAIL_ALERT_ADDRESS

router = APIRouter(prefix="/api/v1/email", tags=["Email Workflows"])
templates = Jinja2Templates(directory="templates/email")
jinja_env = templates.env


##################################
# DAILY NOTIFICATION EMAIL
##################################
# The HTTP endpoint for the Webhook:
@router.post("/send-daily-notification")
def daily_notification_email(request: Request):
    print(f"[DAILY DIGEST NOTIFICATION] Step 1: Starting Process", flush=True)
    # 1. Volume statistics based on time period
    now = datetime.now(timezone.utc)

    cutoff_24hours = run_stage_query(base_table="x_payg_onboarding_log", stage_order=get_param("onboarding","submission_received_stage_order"),
        timeperiod = (now - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M:%S"))
    cutoff_7days = run_stage_query(base_table="x_payg_onboarding_log", stage_order=get_param("onboarding","submission_received_stage_order"),
        timeperiod = (now - timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S"))
    cutoff_1month = run_stage_query(base_table="x_payg_onboarding_log", stage_order=get_param("onboarding","submission_received_stage_order"),
        timeperiod = (now - timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S"))
    cutoff_inception = run_stage_query(base_table="x_payg_onboarding_log", stage_order=get_param("onboarding","submission_received_stage_order"))

    print(f"[DAILY DIGEST NOTIFICATION] Step 2: Fetching records", flush=True)
    # 2. Fetch all records received in the last 24 hours
    cutoff_24h_str = (now - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M:%S")
    domain = [
        ("create_date", ">=", cutoff_24h_str)
    ]
    fields = ["id", "x_name", "x_company_name", "create_date"]  # Adjust field names to your schema

    records = odoo.execute_kw(
        "x_payg_onboarding",
        "search_read",
        [domain],
        {"fields": fields, "order": "create_date desc"}
    )    

    bbpayg_logo_b64 = load_image_b64("static/images/BrinaBioPAYG.png")
    brina_medical_b64 = load_image_b64("static/images/BrinaMedical.png")

    # Merge with standard brand assets - logos and signature image
    attachments = []
    attachments.extend(get_email_branding_attachments())

    print(f"[DAILY DIGEST NOTIFICATION] Step 3: Formatting data", flush=True)
    # 3. Format create_date for clean display
    base_url=API_BASE_URL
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
            "submission_time": display_date,
            "download_url": f"{base_url}/portal/onboarding/{r['id']}/download"
        })

    # 4. Render Email Template
    email_header_title="BrinaBio PAYG Daily Onboarding Digest"
    report_date=now.strftime("%A, %d %B %Y")
    email_html = jinja_env.get_template("email_payg_submissions_daily_digest.html").render(
        base_url=API_BASE_URL,
        report_date=report_date,
        records=formatted_records,
        total_today=len(formatted_records),       
        email_header_title= email_header_title,
        cutoff_24hours=cutoff_24hours,
        cutoff_7days=cutoff_7days,
        cutoff_1month=cutoff_1month,
        cutoff_inception=cutoff_inception,
    )

    email_subject = f"{email_header_title} - {report_date}"
    notification_email = DAILY_EMAIL_ALERT_ADDRESS

    print(f"[DAILY DIGEST NOTIFICATION] '{email_header_title} - {report_date}' being sent to {notification_email}", flush=True)
    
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

    print(f"[DAILY DIGEST NOTIFICATION] Email successfully sent", flush=True)
    return {
        "status": "success",
        "reference": submission_reference,
        "recipient": notification_email,
        "attachments": [receipt_filename],
    }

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
        "x_submission_receipt_filename",
        "x_submission_receipt_pdf",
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
        "attachments": [receipt_filename],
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
