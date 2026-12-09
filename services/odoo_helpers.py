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

def run_studio_link():
    ir_model = env["ir.model"]
    ir_model_data = env["ir.model.data"]
    ir_model_fields = env["ir.model.fields"]
    
    # ------------------------------------------------------------------
    # Dynamically find all models starting with "x_payg_"
    # ------------------------------------------------------------------
    payg_models = ir_model.search([("model", "=like", "x_payg_%")])
    target_tables = payg_models.mapped("model")
    
    log(f"[STUDIO XMLID SYNC] Scanning {len(target_tables)} models: {', '.join(target_tables)}")
    
    created_count = 0
    skipped_count = 0
    
    for table_name in target_tables:
        fields = ir_model_fields.search([
            ("model", "=", table_name),
            ("state", "=", "manual"),
            ("name", "=like", "x_%")
        ])
    
        for f in fields:
            existing_xml_id = ir_model_data.search([
                ("model", "=", "ir.model.fields"),
                ("res_id", "=", f.id),
                ("module", "=", "studio_customization")
            ], limit=1)
    
            if existing_xml_id:
                skipped_count += 1
                continue
    
            clean_table_name = table_name.replace(".", "_")
            xml_name = f"field_{clean_table_name}_{f.name}"
    
            # Ensure unique XML ID
            counter = 1
            base_name = xml_name
            while ir_model_data.search([("module", "=", "studio_customization"), ("name", "=", xml_name)], limit=1):
                xml_name = f"{base_name}_{counter}"
                counter += 1
    
            data_vals = {
                "name": xml_name,
                "module": "studio_customization",
                "model": "ir.model.fields",
                "res_id": f.id,
                "noupdate": False,
            }
            if "studio" in ir_model_data._fields:
                data_vals["studio"] = True
    
            ir_model_data.create(data_vals)
            created_count += 1
    
    log(f"[STUDIO XMLID SYNC] Finished: Created {created_count} field XML IDs, skipped {skipped_count}.")

