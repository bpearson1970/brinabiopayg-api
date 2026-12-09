import json
import base64
import os
from fastapi import HTTPException
from datetime import datetime
from services.reports.base import render_html_to_pdf
from services.odoo_helpers import post_chatter_note

CONFIG_PATH = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "../../config/reports_config.json")
)

def _get_report_meta(report_key: str = "onboarding_submission") -> dict:
    with open(CONFIG_PATH, "r") as f:
        config = json.load(f)
    return config.get(report_key, {
        "title": "PAYG On-boarding Submission",
        "filename_prefix": "PAYG_Onboarding_Submission"
    })

def generate_onboarding_submission_pdf(onboarding_id: int, submission_ref: str, odoo_client) -> bytes:
    """Queries Odoo and generates the submission report PDF."""

    meta = _get_report_meta("onboarding_submission")
    report_title = meta["title"]
    filename = f"{meta['filename_prefix']}_{submission_ref}.pdf"
    
    # 1. Fetch base onboarding record
    records = odoo_client.execute_kw(
        "x_payg_onboarding",
        "search_read",
        [[["id", "=", onboarding_id]]],
        {
            "fields": [
                "x_name",
                "x_submitted_by_name",
                "x_submitter_type_value",
                "x_submitted_timestamp",
                "x_signature_image",
                "x_json_payload"
            ],
            "limit": 1
        }
    )
    if not records:
        raise ValueError(f"Onboarding #{onboarding_id} not found.")

    record_summary = records[0]
    payload_str = record_summary.get("x_json_payload") or "[]"
    layout = json.loads(payload_str)

    # 2. Extract reportable fields
    fields_to_read = {
        fld["odoo_field"]
        for cat in layout if not cat.get("exclude_from_report", False)
        for fld in cat.get("fields", [])
        if fld.get("odoo_field")
    }

    # 3. Fetch live values from Odoo
    full_record = {}
    if fields_to_read:
        live_data = odoo_client.execute_kw(
            "x_payg_onboarding",
            "search_read",
            [[["id", "=", onboarding_id]]],
            {"fields": list(fields_to_read), "limit": 1}
        )
        if live_data:
            full_record = live_data[0]

    full_record.update(record_summary)

    # 4. Render using shared PDF helper
    pdf_bytes = render_html_to_pdf(
        "reports/submission_report.html",
        {
            "record": full_record,
            "layout": layout,
            "report_title": report_title,
            "generated_timestamp": datetime.utcnow().strftime("%d %B %Y at %H:%M:%S GMT")
        }
    )

    # 5. Saves the PDF binary, filename, and UTC generated datetime directly onto the x_payg_onboarding record.

    pdf_b64 = base64.b64encode(pdf_bytes).decode("utf-8")
    
    # Odoo datetime fields expect string in UTC format: 'YYYY-MM-DD HH:MM:SS'
    now_utc_str = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")

    vals = {
        "x_submission_report_pdf": pdf_b64,
        "x_submission_report_filename": filename,
        "x_submission_report_generated": now_utc_str,
    }

    odoo_client.execute_kw(
        "x_payg_onboarding",
        "write",
        [[onboarding_id], vals]
    )
    print(f"[ODOO UPDATE] Saved PDF report to #{onboarding_id} at {now_utc_str}", flush=True)

    # 6. Post chatter note to Odoo record
    chat_response = post_chatter_note(
        "x_payg_onboarding",
        onboarding_id,
        f"📄 <b>{report_title}</b> generated: <code>{filename}</code>"
    )
    print(f"[ODOO MESSAGE] {chat_response}", flush=True)
