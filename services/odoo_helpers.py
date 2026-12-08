# services/odoo_helpers.py

from typing import Optional, List, Dict, Any
from services.odoo_client import odoo


def post_chatter_note(
    model: str,
    record_id: int,
    body_html: str,
    attachment_ids: Optional[List[int]] = None
) -> Optional[int]:
    """Posts a rich HTML internal note to Chatter."""
    try:
        kwargs: Dict[str, Any] = {
            "body": body_html,
            "message_type": "comment",
            "subtype_xmlid": "mail.mt_note",
            "body_is_html": True,
        }
        if attachment_ids:
            kwargs["attachment_ids"] = attachment_ids

        return odoo.execute_kw(model, "message_post", [[record_id]], kwargs)
    except Exception as e:
        print(f"[ODOO ERROR] Failed to post chatter note to {model} #{record_id}: {e}", flush=True)
        return None

def set_onboarding_stage_by_order(onboarding_id: int, stage_order: int | str):
    """
    Finds the stage in Odoo matching x_order and updates x_stage_id on the onboarding record.
    """
    stages = odoo.execute_kw(
        "x_payg_onboarding_stages",
        "search_read",
        [[("x_order", "=", str(stage_order))]],
        {"fields": ["id", "x_name"], "limit": 1}
    )
    if not stages:
        print(f"[COMM STAGE WARNING] Stage with order '{stage_order}' not found in Odoo.", flush=True)
        return False

    new_stage_id = stages[0]["id"]
    odoo.execute_kw(
        "x_payg_onboarding",
        "write",
        [[onboarding_id], {"x_stage_id": new_stage_id}]
    )
    return True

def supersede_older_comms(onboarding_id: int, comm_type: str = "Submission Review"):
    """Marks any previous open communication records for this onboarding row as superseded."""
    try:
        old_comms = odoo.execute_kw(
            "x_payg_onboarding_comm",
            "search",
            [[
                ("x_onboarding_id", "=", onboarding_id),
                ("x_comm_type", "=", comm_type),
                ("x_open", "=", True)
            ]]
        )
        if old_comms:
            odoo.execute_kw(
                "x_payg_onboarding_comm",
                "write",
                [old_comms, {
                    "x_open": False,
                    "x_close_reason": "Superceded by new email - force close"
                }]
            )
    except Exception as e:
        print(f"[COMMS WARN] Could not supersede older comms: {e}", flush=True)
