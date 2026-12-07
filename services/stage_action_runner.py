import json
import os
from services.reports.submission_report_pdf import (
    generate_onboarding_submission_pdf,
    attach_submission_pdf_to_odoo
)
from core.odoo_client import odoo

CONFIG_PATH = os.path.join(os.path.dirname(__file__), "../config/stage_actions.json")

def load_stage_actions() -> dict:
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)

# Map action IDs to actual functions
ACTION_HANDLERS = {
    "generate_submission_pdf": lambda onboarding_id: _handle_submission_pdf(onboarding_id),
    # "verify_tax_id": lambda onboarding_id: _handle_verify_tax(onboarding_id),
}

def _handle_submission_pdf(onboarding_id: int):
    pdf_bytes = generate_onboarding_submission_pdf(onboarding_id, odoo)
    filename = f"PAYG_Submission_{onboarding_id}.pdf"
    attach_submission_pdf_to_odoo(onboarding_id, pdf_bytes, filename, odoo)
    return {"message": f"Successfully generated and attached {filename}"}

def execute_action(action_id: str, onboarding_id: int):
    """Executes a single action by its string identifier."""
    handler = ACTION_HANDLERS.get(action_id)
    if not handler:
        raise ValueError(f"Action '{action_id}' has no registered handler.")
    return handler(onboarding_id)
