import os
import json
from services.reports.submission_report_pdf import (
    generate_onboarding_submission_pdf,
    attach_submission_pdf_to_odoo,
)
from services.odoo_client import odoo

CONFIG_PATH = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "../config/stage_actions.json")
)

def load_stage_actions() -> dict:
    if not os.path.exists(CONFIG_PATH):
        print(f"[STAGE ACTION WARNING] Config file not found at: {CONFIG_PATH}", flush=True)
        return {}
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)

def run_generate_submission_pdf(onboarding_id: int):
    """Generates the PDF report and attaches it back to the Odoo record."""
    try:
        print(f"[ACTION: PDF] Starting PDF generation for #{onboarding_id}...", flush=True)
        pdf_bytes = generate_onboarding_submission_pdf(onboarding_id, odoo)
        filename = f"PAYG_Submission_{onboarding_id}.pdf"
        attach_submission_pdf_to_odoo(onboarding_id, pdf_bytes, filename, odoo)
        print(f"[ACTION: PDF SUCCESS] Attached {filename} to #{onboarding_id}", flush=True)
        return {"status": "success", "filename": filename}
    except Exception as e:
        print(f"[ACTION: PDF ERROR] Failed for #{onboarding_id}: {e}", flush=True)
        return {"status": "error", "error": str(e)}

# Central map linking action ID in JSON to Python handler
ACTION_MAP = {
    "generate_submission_pdf": run_generate_submission_pdf,
}

def execute_stage_actions(stage_order: int | str, onboarding_id: int):
    """
    Looks up actions for the given stage order from JSON and executes
    any actions where auto_allowed == True.
    """
    actions_catalog = load_stage_actions()
    stage_key = str(stage_order)
    stage_config = actions_catalog.get(stage_key)

    if not stage_config:
        print(f"[STAGE ACTIONS] No actions configured for stage order '{stage_key}'", flush=True)
        return

    actions = stage_config.get("actions", [])
    print(f"[STAGE ACTIONS] Found {len(actions)} action(s) for stage [{stage_key}]", flush=True)

    for action in actions:
        action_id = action.get("id")
        auto_allowed = action.get("auto_allowed", False)

        if not auto_allowed:
            print(f"  ↪ Skipping '{action_id}' (manual only / auto_allowed=False)", flush=True)
            continue

        handler = ACTION_MAP.get(action_id)
        if handler:
            print(f"  ⚡ Executing auto action: '{action_id}'", flush=True)
            handler(onboarding_id)
        else:
            print(f"  ⚠ No handler registered in ACTION_MAP for '{action_id}'", flush=True)
