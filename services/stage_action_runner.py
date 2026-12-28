import os
import json
from services.reports.submission_report_pdf import (
    generate_onboarding_submission_pdf
)

from services.odoo_client import odoo

from routers.email import (
    send_submission_review_email_core,
    send_notification_submission_email,
)

from services.odoo_helpers import get_odoo_param

CONFIG_PATH = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "../config/stage_actions.json")
)

SEND_INTERNAL_SUBMISSION_NOTIFICATION = int(get_odoo_param("payg.send_internal_submission_notification", default=1))

# ============================================================================
# 1. LOAD STAGE ACTIONS 
#    /config/stage_actions.json
# ============================================================================

def load_stage_actions() -> dict:
    if not os.path.exists(CONFIG_PATH):
        print(f"[STAGE ACTION WARNING] Config file not found at: {CONFIG_PATH}", flush=True)
        return {}
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)

# ============================================================================
# 2. THE RUNNER ENGINE
#    Reads the JSON actions for this stage, looks up each handler in
#    ACTION_MAP, and runs it.
# ============================================================================

def execute_stage_actions_and_advance(
    stage_id: int, 
    stage_order: int | str, 
    onboarding_id: int, 
    next_stage_id: int | None,
    next_stage_order: int | str = "None", 
    submission_ref: str = None
):
    actions_catalog = load_stage_actions()
    stage_key = str(stage_order)
    stage_config = actions_catalog.get(stage_key, {})
    actions = stage_config.get("actions", [])

    all_succeeded = True
    for action in actions:
        action_label = action.get("label")
        environmental_control = 1
        env_var_name = action.get("environmental_control")
        if env_var_name:
            env_val = os.getenv(env_var_name, "1")
            # Safely convert string "1"/"0" to integer 1/0
            try:
                environmental_control = int(env_val)
            except (ValueError, TypeError):
                environmental_control = 1
        
        if environmental_control == 0:
            print(f"[ACTION SKIPPED] Action '{action_label}' | {env_var_name} set to '{env_val}'", flush=True)
            continue
            
        else:
            if action.get("auto_allowed", False):
                action_id = action.get("id")
                
                # --- THIS IS WHERE THE HANDLER IS LOOKED UP AND CALLED ---
                handler = ACTION_MAP.get(action_id)
                if handler:
                    try:
                        success = handler(
                            onboarding_id=onboarding_id,
                            submission_ref=submission_ref,
                            stage_order=stage_order,
                        )
                        if not success:
                            all_succeeded = False
                            break
                    except Exception as e:
                        print(f"[ACTION ERROR] Action '{action_id}' failed: {e}", flush=True)
                        all_succeeded = False
                        break
                else:
                    print(f"[ACTION WARNING] No handler mapped for action '{action_id}' in ACTION_MAP", flush=True)
                    #Need this next line to ensure the auto advance halts
                    all_succeeded = False

    # Advance stage if auto allowed, all actions succeeded, and next stage exists
    if all_succeeded and next_stage_id:
        current = odoo.execute_kw(
            "x_payg_onboarding", 
            "read", 
            [[onboarding_id], ["x_stage_id"]]
        )
        current_stage = current[0]["x_stage_id"][0] if current and current[0].get("x_stage_id") else None

        if current_stage != next_stage_id:
            print(f"[WORKFLOW ADVANCE] Moving {submission_ref} [ID# {onboarding_id}] from Stage {stage_order} to next Stage {next_stage_order}", flush=True)
            odoo.execute_kw(
                "x_payg_onboarding",
                "write",
                [[onboarding_id], {"x_stage_id": next_stage_id}]
            )
        else:
            print(f"[WORKFLOW GUARD] Record #{onboarding_id} is already at stage {next_stage_id}. Halting.", flush=True)
    else:
        print(f"[WORKFLOW GUARD] Record #{onboarding_id} failed at Stage [{stage_order}] - Workflow has stopped.", flush=True)

# ============================================================================
# 3. ACTION CODE
#    Each Action needs to be defined in ACTION_MAP (see below) to run it.
# ============================================================================

#######################################
# GENERATE PDF
#######################################
def run_generate_submission_pdf(onboarding_id: int, **kwargs):
    submission_ref = kwargs.get("submission_ref")
    print(f"[ACTION: PDF] Generating submission PDF for {submission_ref} [ID #{onboarding_id}] ...", flush=True)
    
    # 1. Fallback to read x_name from Odoo if submission_ref wasn't passed in
    if not submission_ref:
        rec = odoo.execute_kw("x_payg_onboarding", "read", [[onboarding_id], ["x_name"]])
        submission_ref = rec[0].get("x_name") if rec and rec[0].get("x_name") else str(onboarding_id)

    # 2. Name the file with the submission reference
    filename = f"PAYG_Onboarding_{submission_ref}.pdf"

    # 3. Generate and attach
    pdf_bytes = generate_onboarding_submission_pdf(onboarding_id, submission_ref, odoo)
    
    print(f"[ACTION: PDF SUCCESS] Attached {filename} to {submission_ref} [ID #{onboarding_id}]", flush=True)
    return True

##########################################
# GENERATE SUBMISSION CONFIRMATION EMAIL
##########################################
def run_send_submission_confirmation_email(onboarding_id: int, **kwargs):
    """
    Directly triggers the submission confirmation email.
    Used by both automatic stage transitions and manual button clicks.
    """
    submission_ref = kwargs.get("submission_ref")
    print(f"[ACTION: EMAIL] Starting confirmation email process for {submission_ref} [ID:#{onboarding_id}]...", flush=True)
    try:
        # 1. Fetch required fields from x_payg_onboarding
        rec = odoo.execute_kw(
            "x_payg_onboarding",
            "read",
            [[onboarding_id], ["x_name", "x_company_name"]],
        )
        if not rec:
            print(f"[ACTION: EMAIL ERROR] Record #{onboarding_id} not found in Odoo", flush=True)
            return False

        record_data = rec[0]
        x_name = record_data.get("x_name") or submission_ref
        x_company_name = record_data.get("x_company_name") or ""

        # 2. Call your existing python service/function directly
        result = send_submission_review_email_core(x_company_name=x_company_name, x_name=x_name)
        
        print(f"[ACTION: EMAIL SUCCESS] Confirmation email sent for {x_name} ({x_company_name})", flush=True)
        return True

    except Exception as e:
        print(f"[ACTION: EMAIL ERROR] Failed to send email for {submission_ref} [ID:#{onboarding_id}]: {e}", flush=True)
        return False

##########################################
# SUBMISSION NOTIFICATION EMAIL (INTERNAL)
##########################################
def run_send_submission_notification_email(onboarding_id: int, **kwargs):
    """
    Directly triggers the submission notification email to designated internal distribution list
    """

    # First check if SEND_INTERNAL_SUBMISSION_NOTIFICATION is ON (=1)
    notification_send = SEND_INTERNAL_SUBMISSION_NOTIFICATION
    if str(notification_send).strip() != "1":
        print(f"[ACTION: NOTIFICATION IS OFF] SEND INTERNAL SUBMISSION_NOTIFICATION = '{notification_send}'", flush=True)
        return True
        
    submission_ref = kwargs.get("submission_ref")
    print(f"[ACTION: EMAIL] Starting notification email process for {submission_ref} [ID:#{onboarding_id}] ...", flush=True)
    try:
        # 1. Fetch required fields from x_payg_onboarding
        rec = odoo.execute_kw(
            "x_payg_onboarding",
            "read",
            [[onboarding_id], ["x_name", "x_company_name"]],
        )
        if not rec:
            print(f"[ACTION: EMAIL ERROR] Record #{onboarding_id} not found in Odoo", flush=True)
            return False

        record_data = rec[0]
        x_name = record_data.get("x_name") or submission_ref
        x_company_name = record_data.get("x_company_name") or ""

        # 2. Call your existing python service/function directly
        result = send_notification_submission_email(onboarding_id=onboarding_id)
        recipient = result.get("recipient") if isinstance(result, dict) else "unknown"
        
        print(f"[ACTION: NOTIFICATION EMAIL SUCCESS] notification email sent for {x_name} ({x_company_name}) to {recipient}", flush=True)
        return True

    except Exception as e:
        print(f"[ACTION: NOTIFICATION EMAIL ERROR] Failed to send notification email for {submission_ref} [ID:#{onboarding_id}]: {e}", flush=True)
        return False

#####################################################
# RESPONSES FROM SUBMISSION CONFIRMATION EMAIL
#####################################################
def get_action_callback_stage(action_id: str, callback_key: str, default: int = None) -> int | None:
    """
    Looks up the target stage_order for a given callback key in stage_actions.json.
    Example: get_action_callback_stage("send_submission_confirmation_email", "confirm") -> 60
    """
    catalog = load_stage_actions()
    for _, stage_info in catalog.items():
        if not isinstance(stage_info, dict):
            continue
        for act in stage_info.get("actions", []):
            if act.get("id") == action_id:
                callbacks = act.get("callbacks", {})
                return callbacks.get(callback_key, default)
    return default



# ============================================================================
# 4. THE ACTION MAP DICTIONARY
#    Maps the string "id" from stage_actions.json to the Python function above.
# ============================================================================

ACTION_MAP = {
    "generate_submission_pdf": run_generate_submission_pdf,
    "send_submission_confirmation_email": run_send_submission_confirmation_email,
    "submission_notification": run_send_submission_notification_email,
}
