# core/config.py
import os
import json

from functools import lru_cache
from services.odoo_client import odoo

# Base URL & Security
API_BASE_URL = os.getenv("BASE_URL", "https://brinabiopayg-api-dev.onrender.com").rstrip("/")
API_KEY = os.getenv("BRINABIOPAYG_API_KEY", "")
UNDER_MAINTENANCE = os.getenv("UNDER_MAINTENANCE", "0") == "1"

# API Documentation
SHOW_DOCS = os.getenv("SHOW_DOCS", "0") == "1"

# Portal Authentication Settings
PORTAL_SESSION_SECRET = os.getenv("PORTAL_SESSION_SECRET", "super-secret-dev-key-change-in-prod")
PORTAL_COOKIE_NAME = "payg_portal_session"
PORTAL_TOKEN_EXPIRY_HOURS = int(os.getenv("PORTAL_TOKEN_EXPIRY_HOURS", "24"))
PORTAL_TOTP_ISSUER = os.getenv("PORTAL_TOTP_ISSUER", "BrinaBio PAYG")

# Base & Config Directories
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_DIR = os.path.join(BASE_DIR, "config")

# Config Files
CLIENT_MAP_FILENAME = os.getenv("CLIENT_MAP_FILE", "client_map.json")
CLIENT_MAP_FILE = os.path.join(CONFIG_DIR, CLIENT_MAP_FILENAME)
VERSION_FILE_PATH = os.path.join(CONFIG_DIR, "version.json")
SECTION_CATALOG = os.path.join(CONFIG_DIR, "section_catalog.json")
PARAMETER_FILE = os.path.join(CONFIG_DIR, "global_parameters.json")

# Storage Directories
DATA_DIR = os.getenv("DATA_DIR", "/var/data")
try:
    os.makedirs(DATA_DIR, exist_ok=True)
except (PermissionError, OSError):
    DATA_DIR = os.path.join(BASE_DIR, "data")

EVENT_DIR = os.path.join(DATA_DIR, "event_deposit")
LOG_DIR = os.path.join(DATA_DIR, "log_deposit")
ONBOARD_SUBMISSIONS_DIR = os.path.join(DATA_DIR, "onboard", "submissions")
ONBOARD_RECEIPTS_DIR = os.path.join(DATA_DIR, "onboard", "odoo_receipts")  # <-- ADD THIS

for directory in [EVENT_DIR, LOG_DIR, ONBOARD_SUBMISSIONS_DIR, ONBOARD_RECEIPTS_DIR]:
    os.makedirs(directory, exist_ok=True)

# Load Global Parameters
@lru_cache(maxsize=1)
def load_global_parameters() -> dict:
    """Reads and caches global parameters JSON in memory."""
    if not os.path.exists(PARAMETER_FILE):
        print(f"[CONFIG WARNING] {PARAMETER_FILE} not found.", flush=True)
        return {}
    try:
        with open(PARAMETER_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        print(f"[CONFIG ERROR] Failed to read {PARAMETER_FILE}: {e}", flush=True)
        return {}

def get_param(section: str, key: str, default=None):
    """Generic lookup: get_param('onboarding', 'submission_received_stage_order', 10)"""
    return load_global_parameters().get(section, {}).get(key, default)


# Table Queries
def run_stage_query (base_table: str, stage_order: int, **kwargs):
    # Get the stage_id from x_payg_onboarding_stages based on x_order (stage_order)
    stage_id = get_stage_id_by_order(base_table="x_payg_onboarding_stages", order_value=stage_order)

    base_domain = []
    if stage_id:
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
