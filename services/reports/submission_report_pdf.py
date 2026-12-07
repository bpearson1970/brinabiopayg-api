import json
import base64
from datetime import datetime
from services.reports.base import render_html_to_pdf

def generate_onboarding_submission_pdf(onboarding_id: int, odoo_client) -> bytes:
    """Queries Odoo and generates the submission report PDF."""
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
    return render_html_to_pdf(
        "reports/submission_report.html",
        {
            "record": full_record,
            "layout": layout,
            "generated_timestamp": datetime.utcnow().strftime("%d %B %Y at %H:%M:%S GMT")
        }
    )

def attach_submission_pdf_to_odoo(onboarding_id: int, pdf_bytes: bytes, filename: str, odoo_client):
    """Encodes and writes the PDF back to Odoo."""
    pdf_b64 = base64.b64encode(pdf_bytes).decode("utf-8")
    odoo_client.execute_kw(
        "x_payg_onboarding",
        "write",
        [
            [onboarding_id],
            {
                "x_submission_receipt_pdf": pdf_b64,
                "x_submission_receipt_filename": filename
            }
        ]
    )
