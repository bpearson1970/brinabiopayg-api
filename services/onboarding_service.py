# --------------------------------------------------
# Odoo Onboarding Integration
# --------------------------------------------------
# services/onboarding_service.py

import json
import os
from datetime import datetime, timezone
from services.odoo_client import odoo
from core.config import CONFIG_DIR, ONBOARD_RECEIPTS_DIR
from core.config import get_param

# --------------------------------------------------
# Load field mappings
# --------------------------------------------------
FIELD_MAP_FILE = os.path.join(CONFIG_DIR, "field_map.json")

def load_field_map():
    with open(FIELD_MAP_FILE, "r", encoding="utf-8") as f:
        return json.load(f)

def build_odoo_values(data, field_map_categories=None):
    """
    1. Flattens field_map.json to map form_field -> odoo_field.
    2. Maps submitted form data to the Odoo record values dictionary.
    3. Identifies unexpected/unmapped keys and saves them to 'x_unmapped_fields'.
    4. Attaches the structured audit & report blueprint to 'x_json_payload'.
    """
    if field_map_categories is None:
        field_map_categories = load_field_map()

    # 1. Flatten the nested structure
    flat_map = {}
    for cat in field_map_categories:
        for fld in cat.get("fields", []):
            flat_map[fld["form_field"]] = fld["odoo_field"]
    
    # 2. Map known fields from incoming payload into Odoo values
    vals = {}
    for source_field, target_field in flat_map.items():
        if source_field in data:
            vals[target_field] = data[source_field]

    # Convert x_version string to Many2one integer ID
    version_val = vals.get("x_version")
    if version_val:
        if not isinstance(version_val, int):
            try:
                matched = odoo.search_read(
                    "x_payg_version",
                    [("x_name", "=", str(version_val).strip())],
                    ["id", "x_name"],
                    limit=1
                )
                if matched and len(matched) > 0:
                    vals["x_version"] = matched[0]["id"]
                else:
                    print(f"[ODOO ONBOARD] No matching x_payg_version found for '{version_val}'")
                    vals["x_version"] = False
            except Exception as e:
                print(f"[ODOO ONBOARD] Failed to resolve version ID for '{version_val}': {e}")
                vals["x_version"] = False

    # 3. Handle unmapped fields
    incoming_keys = set(data.keys())
    mapped_keys = set(flat_map.keys())
    unmapped = incoming_keys - mapped_keys
    unmapped.discard("signature_image")

    if unmapped:
        unmapped_data = {k: data[k] for k in unmapped}
        vals["x_unmapped_fields"] = json.dumps(unmapped_data, indent=2)
    else:
        vals["x_unmapped_fields"] = False

    # 4. Signature handling
    signature_image = data.get("signature_image")
    if signature_image:
        if "," in signature_image:
            signature_image = signature_image.split(",", 1)[1]
        vals["x_signature_image"] = signature_image
    
    # 5. Report layout JSON
    vals["x_json_payload"] = build_report_layout_json(data, field_map_categories)

    # 6. Get the Submission Received stage_id based on the order number from global_parameters.json (returns 10 as default)
    stage_order = get_param("onboarding", "submission_received_stage_order", 10)
    
    stages = odoo.search_read(
        "x_payg_onboarding_stages",
        [("x_order", "=", stage_order)],
        ["id"],
        limit=1
    )
    stage_id = stages[0]["id"] if stages else False
    vals["x_stage_id"] = stage_id

    # 7. Get the Submission Pre-Confirmation Review stage_id based on the order number from global_parameters.json (returns 20 as default)
    stage_order = get_param("onboarding", "review_submission_stage_order", 20)
    
    stages = odoo.search_read(
        "x_payg_onboarding_stages",
        [("x_order", "=", stage_order)],
        ["x_auto"],
        limit=1
    )
    auto_stage = bool(stages[0].get("x_auto", False)) if stages else False
    vals["x_preconfrev"] = auto_stage
    
    # 8. Final return
    return vals

def build_report_layout_json(data, field_map_categories=None):
    """
    Creates the dynamic audit trail & report blueprint JSON string.
    """
    report_layout = []

    for cat in field_map_categories:
        submitted_fields = []
        sorted_fields = sorted(cat.get("fields", []), key=lambda x: x.get("sequence", 999))

        for fld in sorted_fields:
            form_key = fld["form_field"]
            odoo_key = fld.get("odoo_field", "")

            if form_key not in data:
                continue
    
            val = data.get(form_key)
            if val is None:
                val = ""
                
            is_filename_text = (
                "filename" in form_key.lower() 
                or "filename" in odoo_key.lower()
            )

            is_binary_file = not is_filename_text and (
                fld.get("type") in ("binary", "file")
                or fld.get("is_file", False)
                or form_key.lower().endswith(("_pdf", "_file", "_doc", "_attachment"))
                or odoo_key.lower().endswith(("_pdf", "_file", "_doc", "_attachment"))
            )

            if is_binary_file:
                if val:
                    filename = (
                        data.get(f"{form_key}_filename") 
                        or data.get(fld.get("filename_field", ""))
                        or data.get("x_submission_receipt_filename", "")
                    )
                    display_comment = f"[File Attached: {filename}]" if filename else "[File Attached]"
                else:
                    display_comment = ""

                field_entry = {
                    "odoo_field": odoo_key,
                    "is_file": True,
                    "filename_field": fld.get("filename_field"),
                    "value": display_comment
                }
            else:
                field_entry = {
                    "odoo_field": odoo_key,
                    "is_file": False,
                    "value": str(val).strip() if isinstance(val, str) else val
                }
                
            if "label" in fld:
                field_entry["label"] = fld["label"]

            if "sequence" in fld:
                field_entry["sequence"] = fld["sequence"]

            submitted_fields.append(field_entry)

        if submitted_fields:
            report_layout.append({
                "category": cat["category"],
                "exclude_from_report": cat.get("exclude_from_report", False),
                "fields": submitted_fields
            })

    return json.dumps(report_layout, indent=2)

def process_submission_for_odoo(data):
    field_map_categories = load_field_map()
    vals = build_odoo_values(data, field_map_categories)
    vals["x_report_layout_json"] = build_report_layout_json(data, field_map_categories)
    return vals

# --------------------------------------------------
# Create onboarding record & receipt
# --------------------------------------------------

def create_odoo_receipt(submission_reference, odoo_record_id, status, response_data):
    receipt = {
        "submission_reference": submission_reference,
        "odoo_record_id": odoo_record_id,
        "status": status,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "response": response_data
    }

    receipt_file = os.path.join(ONBOARD_RECEIPTS_DIR, f"{submission_reference}.receipt.json")
    receipt_json = json.dumps(receipt, indent=4)

    with open(receipt_file, "w", encoding="utf-8") as file:
        file.write(receipt_json)

    return receipt_json

def create_onboarding_record(data):
    vals = build_odoo_values(data)
    record_id = odoo.create("x_payg_onboarding", vals)

    receipt_json = create_odoo_receipt(
        submission_reference=data["x_submit_reference"],
        odoo_record_id=record_id,
        status="success",
        response_data={"record_id": record_id}
    )

    odoo.write("x_payg_onboarding", record_id, {
        "x_odoo_receipt": receipt_json
    })

    return record_id
