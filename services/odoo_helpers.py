# services/odoo_helpers.py

import os
import json

from typing import Optional, List, Dict, Any
from services.odoo_client import odoo
from core.config import ENVIRONMENT, ODOO_SYSTEM_PARAMETER_JSON

SYSTEM_CONFIG_CATEGORY_ORDER = [
    "Portal Settings",
    "PAYG Submission Daily Digest",
    "PAYG Submission Notification",
    "DEV / PROD Mapping Files",
    "Other Settings",
    "Unassigned",
]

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

def run_studio_link() -> dict:
    """
    Scans all models starting with 'x_payg_' and ensures all manual 'x_' fields
    have an ir.model.data entry under module 'studio_customization'.
    """
    # 1. Find all models starting with 'x_payg_'
    payg_model_records = odoo.execute_kw(
        "ir.model",
        "search_read",
        [[["model", "=like", "x_payg_%"]]],
        {"fields": ["model"]}
    )
    target_tables = [m["model"] for m in payg_model_records]

    print(f"[STUDIO XMLID SYNC] Scanning {len(target_tables)} models: {', '.join(target_tables)}", flush=True)

    # 2. Check if 'studio' field exists on ir.model.data
    data_fields = odoo.execute_kw(
        "ir.model.data",
        "fields_get",
        [["studio"]],
        {"attributes": ["type"]}
    )
    has_studio_field = "studio" in data_fields

    created_count = 0
    skipped_count = 0

    for table_name in target_tables:
        # Find all manual custom fields on this model
        custom_fields = odoo.execute_kw(
            "ir.model.fields",
            "search_read",
            [[
                ["model", "=", table_name],
                ["state", "=", "manual"],
                ["name", "=like", "x_%"]
            ]],
            {"fields": ["id", "name"]}
        )

        for f in custom_fields:
            field_id = f["id"]
            field_name = f["name"]

            # Check if XML ID already registered in studio_customization
            existing = odoo.execute_kw(
                "ir.model.data",
                "search_count",
                [[
                    ["model", "=", "ir.model.fields"],
                    ["res_id", "=", field_id],
                    ["module", "=", "studio_customization"]
                ]]
            )

            if existing > 0:
                skipped_count += 1
                continue

            clean_table_name = table_name.replace(".", "_")
            xml_name = f"field_{clean_table_name}_{field_name}"

            # Ensure unique XML ID
            counter = 1
            base_name = xml_name
            while True:
                exists = odoo.execute_kw(
                    "ir.model.data",
                    "search_count",
                    [[
                        ["module", "=", "studio_customization"],
                        ["name", "=", xml_name]
                    ]]
                )
                if not exists:
                    break
                xml_name = f"{base_name}_{counter}"
                counter += 1

            data_vals = {
                "name": xml_name,
                "module": "studio_customization",
                "model": "ir.model.fields",
                "res_id": field_id,
                "noupdate": False,
            }
            if has_studio_field:
                data_vals["studio"] = True

            odoo.execute_kw("ir.model.data", "create", [data_vals])
            created_count += 1

    msg = f"Finished: Created {created_count} field XML IDs, skipped {skipped_count} existing."
    print(f"[STUDIO XMLID SYNC] {msg}", flush=True)

    return {
        "models_scanned": len(target_tables),
        "created_count": created_count,
        "skipped_count": skipped_count,
        "message": msg
    }

# Stage Table Queries
def run_stage_query (base_table: str, stage_order: int, **kwargs):
    # Get the stage_id from x_payg_onboarding_stages based on x_order (stage_order)
    stage_id = get_stage_id_by_order(base_table="x_payg_onboarding_stages", order_value=stage_order)

    base_domain = []
    base_domain.append(("x_stage_id", "=", stage_id))

    timeperiod = kwargs.get("timeperiod")
        
    if timeperiod:
        base_domain.append(("create_date", ">=", timeperiod))
    
    record_count = odoo.execute_kw(
        base_table,
        "search_count",
        [base_domain]
    )
    return record_count

def get_stage_id_by_order(base_table: str, order_value: int):
    """
    Fetches the record ID from x_payg_onboarding_stages
    matching the given x_order value.
    """
    stages = odoo.execute_kw(
        "x_payg_onboarding_stages",
        "search_read",
        [[("x_order", "=", order_value)]],
        {
            "fields": ["id", "x_name", "x_order"],
            "limit": 1
        }
    )

    if stages:
        return stages[0]["id"]
    return None

def count_onboarding_submissions(form_ids: list = None, since_datetime: str = None) -> int:
    """
    Counts submissions directly in x_payg_onboarding by create_date.
    - If form_ids is passed, filters for those form IDs.
    - If since_datetime is passed, filters create_date >= since_datetime.
    """
    domain = []
    
    if form_ids:
        # Ensure all form_ids are strings
        clean_ids = [str(fid).strip() for fid in form_ids if str(fid).strip()]
        if clean_ids:
            domain.append(("x_form_id", "in", clean_ids))

    if since_datetime:
        domain.append(("create_date", ">=", since_datetime))

    return odoo.execute_kw(
        "x_payg_onboarding",
        "search_count",
        [domain]
    )

# In-memory store for Odoo system parameters
ODOO_CONFIG: Dict[str, Any] = {}

def load_all_odoo_params(prefix: str = "payg.") -> Dict[str, str]:
    """
    Fetches all parameters matching the prefix using odoo.search_read
    and caches them in ODOO_CONFIG.
    """
    global ODOO_CONFIG
    try:
        records = odoo.search_read(
            model="ir.config_parameter",
            domain=[["key", "=like", f"{prefix}%"]],
            fields=["key", "value"],
            limit=200
        )
        ODOO_CONFIG = {r["key"]: r["value"] for r in (records or [])}
        print(f"[STARTUP CONFIG] Loaded {len(ODOO_CONFIG)} params from Odoo:", flush=True)
        for k, v in ODOO_CONFIG.items():
            print(f"  • {k} = {v}", flush=True)
        return ODOO_CONFIG
        
    except Exception as e:
        print(f"[STARTUP CONFIG ERROR] Could not fetch params from Odoo: {e}", flush=True)
        return ODOO_CONFIG

def get_odoo_param(key: str, default: Optional[str] = None) -> Optional[str]:
    """
    Reads a parameter from cache. If cache is empty, loads it first.
    """
    global ODOO_CONFIG
    if not ODOO_CONFIG:
        load_all_odoo_params(prefix="payg.")
    
    return ODOO_CONFIG.get(key, default)

def sync_system_params_from_seed():
    """
    Reads parameters for the active environment (dev/prod) from seed_path.
    - If the parameter does not exist in Odoo, it creates it.
    - If force_override is True, it overwrites the Odoo value.
    - If force_override is False, it preserves existing Portal/Odoo edits.
    """
    seed_path = ODOO_SYSTEM_PARAMETER_JSON

    if not os.path.exists(seed_path):
        print(f"[SEED CONFIG] No seed file found at '{seed_path}', skipping.", flush=True)
        return

    try:
        with open(seed_path, "r", encoding="utf-8") as f:
            all_seeds = json.load(f)

        # Normalize active environment prefix: "prod" or "dev"
        env_lower = (ENVIRONMENT or "dev").lower()
        env_prefix = "prod" if env_lower in ("prod", "production") else "dev"

        # 1. Fetch current values already in Odoo
        seed_keys = list(all_seeds.keys())
        existing_records = odoo.search_read(
            model="ir.config_parameter",
            domain=[["key", "in", seed_keys]],
            fields=["key", "value"],
            limit=200
        )
        existing_map = {r["key"]: r["value"] for r in (existing_records or [])}

        created_count = 0
        updated_count = 0

        # 2. Iterate and apply based on environment-specific values and force_override
        for key, item in all_seeds.items():
            if isinstance(item, dict):
                # Extract env-specific value, falling back to dev_value or plain value
                raw_val = item.get(f"{env_prefix}_value", item.get("dev_value", item.get("value", "")))
                seed_val = str(raw_val)
                force_override = item.get(f"{env_prefix}_force_override", item.get("force_override", False))
            else:
                seed_val = str(item)
                force_override = False

            if key not in existing_map:
                # Key does not exist in Odoo -> Create it
                odoo.execute_kw("ir.config_parameter", "set_param", [key, seed_val])
                print(f"[SEED CONFIG] + Created in Odoo: {key} = '{seed_val}'", flush=True)
                created_count += 1
            elif force_override and existing_map[key] != seed_val:
                # Key exists, but force_override is True and value changed -> Overwrite
                odoo.execute_kw("ir.config_parameter", "set_param", [key, seed_val])
                print(f"[SEED CONFIG] ↻ Force-Overrode in Odoo: {key} = '{seed_val}' (was '{existing_map[key]}')", flush=True)
                updated_count += 1

        print(f"[SEED CONFIG] Complete for '{ENVIRONMENT}'. Created: {created_count}, Overridden: {updated_count}", flush=True)

    except Exception as e:
        print(f"[SEED CONFIG ERROR] Failed to sync parameters from {seed_path}: {e}", flush=True)

def get_system_parameters_def():
    """
    Returns a dictionary of all parameter definitions with metadata (category,
    category_sort, description, read_only) and values resolved for the active ENVIRONMENT.
    """
    seed_path = ODOO_SYSTEM_PARAMETER_JSON
    if not os.path.exists(seed_path):
        return {}

    try:
        with open(seed_path, "r", encoding="utf-8") as f:
            all_seeds = json.load(f)

        env_lower = (ENVIRONMENT or "dev").lower()
        env_prefix = "prod" if env_lower in ("prod", "production") else "dev"

        resolved = {}
        for key, item in all_seeds.items():
            if isinstance(item, dict):
                raw_val = item.get(f"{env_prefix}_value", item.get("dev_value", item.get("value", "")))
                resolved[key] = {
                    "count": item.get("count"),
                    "description": item.get("description", key),
                    "category": item.get("category", "Other Settings"),
                    "category_sort": item.get("category_sort", 100),
                    "read_only": item.get("read_only", False),
                    "value": str(raw_val),
                    "force_override": item.get(f"{env_prefix}_force_override", item.get("force_override", False))
                }
            else:
                resolved[key] = {
                    "description": key,
                    "category": "Other Settings",
                    "category_sort": 100,
                    "read_only": False,
                    "value": str(item),
                    "force_override": False
                }
        return resolved
    except Exception as e:
        print(f"[SEED CONFIG ERROR] Failed to read parameter definitions: {e}", flush=True)
        return {}

def load_grouped_system_params():
    param_defs = get_system_parameters_def()
    
    grouped_params = {}
    category_sort_map = {}
    
    for key, meta in param_defs.items():
        category = meta.get("category", "General Settings")
        category_sort = meta.get("category_sort", 100)
        category_sort_map[category] = min(category_sort_map.get(category, 100), category_sort)
        
        if category not in grouped_params:
            grouped_params[category] = []
            
        # The default from the JSON seed is stored in meta["value"]
        seed_default = meta.get("value", "")
        force_override = meta.get("force_override", False)
        
        # The live value currently in Odoo
        current_val = get_odoo_param(key, default=seed_default)
        
        grouped_params[category].append({
            "key": key,
            "value": current_val,
            "description": meta.get("description", ""),
            "read_only": meta.get("read_only", False),
            "default": seed_default,           # passes the seed default to Jinja
            "force_override": force_override,   # passes the override bool to Jinja
        })

    if "SYSTEM_CONFIG_CATEGORY_ORDER" in globals():
        def cat_sorter(c):
            try:
                return (0, SYSTEM_CONFIG_CATEGORY_ORDER.index(c))
            except ValueError:
                return (1, category_sort_map.get(c, 100), c)
        categories = sorted(grouped_params.keys(), key=cat_sorter)
    else:    
        categories = sorted(grouped_params.keys(), key=lambda cat: (category_sort_map.get(cat, 100), cat))
        
    return grouped_params, categories

def get_odoo_selection_options(model_name: str, field_name: str, odoo_client=None) -> list[tuple[str, str]]:
    """
    Fetches the selection options for any selection field on any Odoo model.
    Returns a list of tuples: [('admin', 'Administrator'), ('internal', 'Internal User'), ...]
    preserving Odoo's configured order.
    """
    from services.odoo_client import odoo
    client = odoo_client or odoo

    try:
        field_def = client.execute_kw(
            model_name,
            "fields_get",
            [[field_name]],
            {"attributes": ["selection"]}
        )
        return field_def.get(field_name, {}).get("selection", [])
    except Exception as e:
        print(f"[ODOO HELPERS] Failed to fetch selection for {model_name}.{field_name}: {e}", flush=True)
        return []

def get_odoo_selection_map(model_name: str, field_name: str, odoo_client=None) -> dict[str, str]:
    """
    Returns a quick lookup dictionary: {'admin': 'Administrator', 'internal': 'Internal User', ...}
    """
    return dict(get_odoo_selection_options(model_name, field_name, odoo_client))
