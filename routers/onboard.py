# routers/onboard.py
import os
import json
import base64
import importlib

from fastapi import APIRouter, Request, HTTPException, BackgroundTasks, Response
from fastapi.templating import Jinja2Templates
from weasyprint import HTML

from services.onboarding_service import create_onboarding_record
from services.utils import get_client_ip, parse_user_agent
from utils.doc_helpers import get_html_branding_context
from core.config import (
    CLIENT_MAP_FILE,
    SECTION_CATALOG,
    ONBOARD_SUBMISSIONS_DIR,
    SUBMISSIONS_TEMPLATES_DIR,
)
from services.odoo_client import odoo
from services.stage_action_runner import execute_stage_actions_and_advance

router = APIRouter(tags=["Onboarding & Receipts"])
templates = Jinja2Templates(directory=SUBMISSIONS_TEMPLATES_DIR)

CONFIG_PATH = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "../config/reports_config.json")
)

def _load_reports_config() -> dict:
    if not os.path.exists(CONFIG_PATH):
        raise HTTPException(status_code=500, detail="reports_config.json not found")
    with open(CONFIG_PATH, "r") as f:
        return json.load(f)

def get_report_handler(report_key: str):
    """
    Resolves the report generator function dynamically from config.
    Uses 'handler_module' and 'handler_function' if defined in JSON;
    otherwise falls back to convention: services.reports.{report_key}_pdf.generate_{report_key}_pdf
    """
    config = _load_reports_config()
    meta = config.get(report_key)
    if not meta:
        raise HTTPException(status_code=404, detail=f"Report '{report_key}' not defined in config")

    module_name = meta.get("handler_module") or f"services.reports.{report_key}_pdf"
    function_name = meta.get("handler_function") or f"generate_{report_key}_pdf"

    try:
        mod = importlib.import_module(module_name)
        return getattr(mod, function_name)
    except (ImportError, AttributeError) as e:
        raise HTTPException(
            status_code=500,
            detail=f"Could not load generator '{function_name}' from '{module_name}': {str(e)}"
        )

@router.post("/api/v1/reports/{report_key}")
async def generate_report_webhook(report_key: str, request: Request):
    """
    Dynamic webhook endpoint:
    Resolves the generator function from JSON and executes it.
    """
    payload = await request.json()
    
    # Odoo sends the fields in the payload (e.g. {"_id": 123, "x_name": "202612..."})
    onboarding_id = payload.get("id")
    submission_ref = payload.get("x_name")
    if not onboarding_id and not submission_ref:
        raise HTTPException(status_code=400, detail="Missing id or x_name in payload")

    handler = get_report_handler(report_key)

    # Call the resolved handler with whichever arguments your signature expects
    result = handler(onboarding_id=onboarding_id, submission_ref=submission_ref, odoo_client=odoo)

    return {
        "status": "success",
        "report": report_key,
        "ID": onboarding_id,
        "Submission": submission_ref
    }

@router.get("/onboard")
async def onboard_status():
    return {"status": "ok", "message": "Onboarding endpoint ready"}


@router.get("/onboard/{client_code}")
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
                    "file": f"includes/{version_entry['file']}",
                })

    return templates.TemplateResponse(
        request=request,
        name=client_info["template"],
        context={
            "client_code": client_code,
            "form_id": client_info["form_id"],
            "group_name": client_info["group_name"],
            "show_group_name": client_info.get("show_group_name", False),
            "logo": client_info["logo"],
            "active": client_info["active"],
            "form_sections": form_sections,
            "version": request.app.state.current_version,
            **get_html_branding_context(),
        },
    )


@router.post("/onboard")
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
        "odoo_record_id": odoo_record_id,
    }


@router.get("/receipt")
async def receipt(
    request: Request,
    submission_reference: str = "",
    company_name: str = "",
    submitted_by: str = "",
    version: str = "",
    submitted_timestamp: str = "",
    active: str = "",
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
            **get_html_branding_context(),
        },
    )


@router.post("/generate-receipt-pdf")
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
        **get_html_branding_context(),
    )

    pdf = HTML(string=html_content).write_pdf(zoom=0.8)
    pdf_base64 = base64.b64encode(pdf).decode("utf-8")

    return {
        "success": True,
        "submission_reference": data["submission_reference"],
        "filename": f"PAYG_Submission_Receipt_{data['submission_reference']}.pdf",
        "pdf_base64": pdf_base64,
    }

@router.post("/api/v1/onboarding/stage-change-log")
async def handle_stage_change_log(payload: dict, background_tasks: BackgroundTasks):
    """
    Triggered by Odoo Webhook when x_stage_id changes on x_payg_onboarding.
    Creates an immutable audit log record in x_payg_onboarding_log.
    """
    onboarding_id = payload.get("id") or payload.get("_id")
    stage_val = payload.get("x_stage_id")
    submission_ref = payload.get("x_name")

    # Odoo sends many2one as [id, "Name"] or just id
    stage_id = stage_val[0] if isinstance(stage_val, (list, tuple)) else stage_val

    if not onboarding_id or not stage_id:
        print("[STAGE LOG] Missing onboarding_id or stage_id; skipping log.", flush=True)
        return None

    try:
        # 1. Fetch stage record (x_name / display_name and x_description)
        stage_records = odoo.execute_kw(
            "x_payg_onboarding_stages",
            "search_read",
            [[["id", "=", stage_id]]],
            {"fields": ["x_name", "x_description", "x_order", "x_auto", "x_next_stage", "x_awaiting_on", "x_action_from_comm"], "limit": 1}
        )

        stage_name = "Stage"
        stage_desc = ""
        stage_order = "0"
        stage_auto = False
        next_stage_id = ""
        next_stage_order = "None"
        next_stage_name = "None"
        awaiting_on = "None"
        action_from_comm = False

        if stage_records:
            st = stage_records[0]
            stage_name = st.get("x_name") or st.get("display_name") or "Stage"
            stage_desc = st.get("x_description") or ""
            stage_order = st.get("x_order") or "0"
            stage_auto = bool(st.get("x_auto", False))
            raw_awaiting = st.get("x_awaiting_on") or "None"
            action_from_comm = bool(st.get("x_action_from_comm", False))
            
        #Get the selection list description of x_awaiting_on
        if raw_awaiting:
            try:
                fdef = odoo.execute_kw(
                    "x_payg_onboarding_stages",
                    "fields_get",
                    [["x_awaiting_on"]],
                    {"attributes": ["selection"]}
                )
                sel_dict = dict(fdef.get("x_awaiting_on", {}).get("selection", []))
                awaiting_on = sel_dict.get(raw_awaiting, raw_awaiting)
            except Exception:
                awaiting_on = str(raw_awaiting)
            
            # ID of x_next_stage (Many2one: [id, "Name"] or False)
            next_raw = st.get("x_next_stage")
            if next_raw:
                next_stage_id = next_raw[0] if isinstance(next_raw, (list, tuple)) else next_raw

        # Fetch the next stage's x_order & x_name if next_stage_id exists
        if next_stage_id:
            try:
                next_records = odoo.execute_kw(
                    "x_payg_onboarding_stages",
                    "read",
                    [[next_stage_id], ["x_order", "x_name", "display_name"]],
                )
                if next_records:
                    nst = next_records[0]
                    next_stage_order = str(nst.get("x_order") if nst.get("x_order") is not None else "None")
                    next_stage_name = nst.get("x_name") or nst.get("display_name") or "None"
            except Exception as ex:
                print(f"[NEXT STAGE LOOKUP WARNING] Could not read next stage #{next_stage_id}: {ex}", flush=True)
                next_stage_id = ""
                next_stage_order = "None"
                next_stage_name = "None"
        else:
            next_stage_id = ""
            next_stage_order = "None"
            next_stage_name = "None"

        auto = "Automatic" if stage_auto else "Manual"
        
        # 2. Format x_name: "{Stage Name} - {Submission Reference}"
        if submission_ref:
            log_name = f"Stage [{stage_order}]: {submission_ref}"
        else:
            log_name = stage_name
    
        # 3. Build log values
        log_vals = {
            "x_name": log_name,
            "x_notes": stage_desc,
            "x_onboarding_id": onboarding_id,
            "x_stage_id": stage_id,
            "x_action": auto,
            "x_awaiting_on": awaiting_on,
        }

        # 4. Create record in x_payg_onboarding_log
        log_id = odoo.execute_kw(
            "x_payg_onboarding_log",
            "create",
            [log_vals]
        )

        print(f"[STAGE LOG SUCCESS] Log #{log_id} created: '{log_name}' | Action: '{stage_desc}'", flush=True)

        # Print the exact fields for our inspection step:
        print("=" * 60, flush=True)
        print("[ONBOARDING STAGE AUDIT]", flush=True)
        print(f"  Onboarding ID      : {onboarding_id}", flush=True)
        print(f"  Submission Ref     : {submission_ref}", flush=True)
        print(f"  Stage Name         : {stage_name}", flush=True)
        print(f"  Stage Order        : {stage_order}", flush=True)
        print(f"  Stage Auto         : {stage_auto}", flush=True)
        print(f"  Action from Comm   : {action_from_comm}", flush=True)
        print(f"  Next Stage Order   : {next_stage_order}{f' [id={next_stage_id}]' if next_stage_id else ''}", flush=True)
        print(f"  Awaiting On        : {awaiting_on} ({raw_awaiting})", flush=True)
        print("=" * 60, flush=True)

        # 5. KICK OFF AUTO ACTIONS IF stage_auto IS TRUE
        if stage_auto:
            print(f"[WORKFLOW] Dispatching auto actions for Stage {stage_order}...", flush=True)
            background_tasks.add_task(
                execute_stage_actions_and_advance,
                stage_id,
                stage_order,
                onboarding_id,
                next_stage_id,
                next_stage_order,
                submission_ref,  # <--- Pass submission_ref here
            )
        else:
            if raw_awaiting == "payg":
                print(f"[WORKFLOW] Stage {stage_order} is MANUAL (Awaiting PAYG). Creating Action Ticket...", flush=True)

                # Format action name: "{submission_ref}: {log_id:03d}"
                formatted_log = f"{int(log_id):03d}" if log_id else "000"
                action_name = f"{submission_ref}: {formatted_log}" if submission_ref else f"ACT-{onboarding_id}-{formatted_log}"

                # Fetch latest comm message if available
                action_description = f"Stage [{stage_order}]: Awaiting PAYG team action - {stage_name}"
                initial_comment = "Action not driven by Communication"
                comm_id=""

                if action_from_comm:
                    try:
                        latest_comm = odoo.execute_kw(
                            "x_payg_onboarding_comm",
                            "search_read",
                            [[["x_onboarding_id", "=", onboarding_id]]],
                            {"fields": ["x_name", "x_response_action", "id", "x_response_notes", "x_comm_type"], "limit": 1, "order": "id desc"}
                        )
                        if latest_comm:
                            c = latest_comm[0]
                            comm_description = c.get("x_name")
                            comm_type = c.get("x_comm_type")
                            comm_action = c.get("x_response_action")
                            comm_id = c.get("id")
                            comm_note = c.get("x_response_notes")
                            comm_text = f"Comms ID: {comm_id}: {comm_type} | {comm_action} | '{comm_note}'"
                            if comm_text:
                                initial_comment = comm_text
                    except Exception as ex:
                        print(f"[ACTION WARNING] Could not read comms record: {ex}", flush=True)

                # 1. Create Header: x_payg_onboarding_actions
                action_vals = {
                    "x_name": action_name,
                    "x_onboarding_id": int(onboarding_id),
                    "x_description": action_description,
                    "x_closed": False,
                    "x_opened_by": "Auto",
                    "x_log_id": log_id,
                    "x_stage_order_next": next_stage_order
                }
                action_id = odoo.execute_kw(
                    "x_payg_onboarding_actions",
                    "create",
                    [action_vals]
                )

                # 2. Create Initial Audit Line: x_payg_onboarding_actions_audit
                audit_vals = {
                    "x_action_id": action_id,
                    "x_user": "Auto",
                    "x_comment": initial_comment,
                    "x_closing_action": False,
                    "x_name": "New",  # Placeholder,
                    "x_comm_id": comm_id,
                }
                audit_id = odoo.execute_kw(
                    "x_payg_onboarding_actions_audit",
                    "create",
                    [audit_vals]
                )

                formatted_audit = f"{audit_id:03d}"
                odoo.execute_kw(
                    "x_payg_onboarding_actions_audit",
                    "write",
                    [[audit_id], {"x_name": f"{action_name} / {formatted_audit}"}]
                )
                print(f"[ACTION CREATED] Action #{action_id} '{action_name}' logged with audit #{audit_id}", flush=True)
        
            else:
                print(f"[WORKFLOW] Stage {stage_order} is MANUAL. Awaiting portal action.", flush=True)

        return {
            "status": "success",
            "log_id": log_id,
            "onboarding_id": onboarding_id,
            "stage_order": stage_order,
            "stage_auto": stage_auto,
            "next_stage order": next_stage_order,
            "next_stage_id": next_stage_id,
        }
    
    except Exception as e:
        print(f"[STAGE LOG ERROR] Failed to create stage log: {e}", flush=True)
        return None

###############################################
## DAILY DIGEST LINK TO DOWNLOAD SUBMISSION 
###############################################
@router.get("/onboarding/{onboarding_id}/download")
def download_submission_summary(onboarding_id: int):
    # 1. Query the record from Odoo for the binary PDF and reference name
    fields = ["id", "x_name", "x_submission_report_pdf"]
    
    try:
        records = odoo.execute_kw(
            "x_payg_onboarding",
            "search_read",
            [[("id", "=", onboarding_id)]],
            {"fields": fields, "limit": 1}
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Odoo error: {str(e)}")

    if not records:
        raise HTTPException(status_code=404, detail="Onboarding submission not found")

    record = records[0]
    pdf_base64 = record.get("x_submission_report_pdf")

    # 2. Check if the PDF file exists on this record
    if not pdf_base64:
        raise HTTPException(
            status_code=404, 
            detail="No submission summary PDF attached to this record."
        )

    # 3. Decode base64 bytes
    try:
        pdf_bytes = base64.b64decode(pdf_base64)
    except Exception:
        raise HTTPException(status_code=500, detail="Failed to decode PDF content.")

    # 4. Set clean filename (e.g., "Submission_20261215130819_464453.pdf")
    ref_name = record.get("x_name") or f"ONB_{onboarding_id}"
    filename = f"Submission_{ref_name}.pdf"

    # 5. Return as a PDF download
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            # Use 'attachment' to force instant download, or 'inline' to open in browser tab
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Content-Length": str(len(pdf_bytes)),
        }
    )
