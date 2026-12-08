# routers/comm.py
from datetime import datetime, timezone
from typing import Tuple, Optional
from fastapi import APIRouter, Request, Form
from fastapi.responses import HTMLResponse

from services.odoo_client import odoo
from services.odoo_helpers import post_chatter_note, update_onboarding_stage
from services.utils import get_client_ip, parse_user_agent, render_feedback
from services.stage_action_runner import get_action_callback_stage

router = APIRouter(prefix="/api/v1/comm", tags=["Client Communications"])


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


@router.get("/feedback", response_class=HTMLResponse)
def handle_comm_feedback_get(request: Request, token: str, action: str):
    comm, error_response = get_valid_comm(token)
    if error_response:
        return error_response

    comm_id = comm["id"]
    onboarding_id = (
        comm["x_onboarding_id"][0]
        if isinstance(comm["x_onboarding_id"], (list, tuple))
        else comm["x_onboarding_id"]
    )
    now_utc_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    ip_address = get_client_ip(request)
    user_agent = parse_user_agent(request.headers.get("user-agent", ""))

    # 1. Immediate Confirm
    if action == "confirm":
        # Look up stage from stage_actions.json (defaults to 60)
        target_stage_order = get_action_callback_stage(
            action_id="send_submission_confirmation_email",
            callback_key="confirm",
            default=60
        )

        odoo.execute_kw(
            "x_payg_onboarding_comm",
            "write",
            [[comm_id], {
                "x_open": False,
                "x_response_action": action,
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
        
        # Advance stage to Stage 60 (or whatever is in JSON)
        update_onboarding_stage(
            onboarding_id=onboarding_id,
            stage_order=target_stage_order,
            action_label="Confirmation of Submission Received",
            notes=f"Confirmation received from IP address {ip_address} using {user_agent}"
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
        badge_color="#ea580c" if is_change else "#FFCC00",
        icon="✎" if is_change else "?",
    )


@router.post("/feedback", response_class=HTMLResponse)
def handle_comm_feedback_post(
    request: Request,
    token: str = Form(...),
    action: str = Form(...),
    notes: str = Form(...)
):
    comm, error_response = get_valid_comm(token)
    if error_response:
        return error_response

    comm_id = comm["id"]
    onboarding_id = (
        comm["x_onboarding_id"][0]
        if isinstance(comm["x_onboarding_id"], (list, tuple))
        else comm["x_onboarding_id"]
    )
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

    # Look up stage from JSON: changes -> 40, question -> 50
    default_order = 40 if action == "changes" else 50
    stage_order = get_action_callback_stage(
        action_id="send_submission_confirmation_email",
        callback_key=action,
        default=default_order
    )

    log_action_label = (
        "Request for amendment received"
        if action == "changes"
        else "Request for further information received"
    )

    # Advance stage to 40 or 50 (or whatever is in JSON)
    update_onboarding_stage(
        onboarding_id=onboarding_id,
        stage_order=stage_order,
        action_label=log_action_label,
        notes=f"Request received from IP address {ip_address} using {user_agent}"
    )

    return render_feedback(
        title="Feedback Received",
        heading="Thank You",
        message_body="Your notes have been submitted and attached directly to your onboarding file. Our team will review them promptly.",
        show_thanks=True,
        badge_color="#16a34a",
        icon="✓",
    )
