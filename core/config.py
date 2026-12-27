# core/config.py
import os
import json

from functools import lru_cache
from services.odoo_helpers import load_all_odoo_params, get_odoo_param

# ##########################
# 1. ENVIRONMENTAL VARIABLES
# ##########################

# General
ENVIRONMENT = os.getenv("ENVIRONMENT", "prodn")
BASE_URL = os.getenv("BASE_URL", "https://brinabiopayg-api-dev.onrender.com").rstrip("/")
UNDER_MAINTENANCE = os.getenv("UNDER_MAINTENANCE", "0") == "1"
DATA_DIR = os.getenv("RENDER_DATA_DIRECTORY", "/var/data")

print(f"[ENVIRONMENT DETECTED] Server running in '{ENVIRONMENT.upper()}' mode", flush=True)

# Portal
PORTAL_COOKIE_NAME = "payg_portal_session"
PORTAL_TOTP_ISSUER = os.getenv("PORTAL_TOTP_ISSUER", "BrinaBio PAYG")

# API Documentation
SHOW_DOCS = os.getenv("SHOW_DOCS", "0") == "1"

# Dev / Prodn Mapping config files
CLIENT_MAP_FILENAME = os.getenv("CLIENT_MAP_FILE", "client_map.json")
BROKER_MAP_FILENAME = os.getenv("BROKER_MAP_FILE", "broker_map.json")

# M365 Fixed Settings
M365_GRAPH_ENDPOINT = os.getenv("M365_GRAPH_ENDPOINT", "https://graph.microsoft.com/v1.0/me/sendMail")
M365_TOKEN_FILE = os.getenv("M365_TOKEN_FILE", "m365_token.json")
RENDER_SECRET_PATH = os.getenv("RENDER_SECRET_PATH", "/etc/secrets")

# ##############################################
# 2. Immediately populate Odoo configs on import
# ##############################################
load_all_odoo_params(prefix="payg.")

# Portal Authentication Settings
PORTAL_SESSION_SECRET = get_odoo_param("payg.portal_session_secret", default="not_set")
PORTAL_TOKEN_EXPIRY_HOURS = int(get_odoo_param("payg.portal_token_expiry_hours", default=12))
PORTAL_SESSION_TIMEOUT_MINUTES = int(get_odoo_param("payg.portal_session_timeout_minutes", default=30))

# M365 Email settings
M365_CLIENT_ID = get_odoo_param("payg.M365_client_id", default="not_set")
M365_TENANT_ID = get_odoo_param("payg.M365_tenant_id", default="not_set")

# Other Email Default Settings
DEFAULT_SENDER_DISPLAY_NAME = get_odoo_param("payg.default_sender_display_name", default="PAYG On-boarding Team")
DEFAULT_NOREPLY_EMAIL = get_odoo_param("payg.default_noreply_email", default="noreply@brinamedical.com")

# Odoo Model Names
VERSION_MODEL = get_odoo_param("payg.version_model", default="x_payg_version")
PORTAL_USER_MODEL = get_odoo_param("payg.portal_user_model", default="x_payg_portal_users")

# Notification Settings (distinguish between 'PRODN' and 'DEV')

# Processing Stages
SUBMISSION_RECEIVED_STAGE_ORDER = int(get_odoo_param("payg.submission_received_stage_order", default=10))
REVIEW_SUBMISSION_STAGE_ORDER = int(get_odoo_param("payg.review_submission_stage_order", default=20))

# ######################################
# 3. Base & Config Directories and Files
# ######################################

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_DIR = os.path.join(BASE_DIR, "config")

# Config Files
CLIENT_MAP_FILE = os.path.join(CONFIG_DIR, CLIENT_MAP_FILENAME)
BROKER_MAP_FILE = os.path.join(CONFIG_DIR, BROKER_MAP_FILENAME)
VERSION_FILE_PATH = os.path.join(CONFIG_DIR, "version.json")
SECTION_CATALOG = os.path.join(CONFIG_DIR, "section_catalog.json")
PARAMETER_FILE = os.path.join(CONFIG_DIR, "global_parameters.json")
DAILY_EMAIL_ALERT_ADDRESS = os.getenv("DAILY_EMAIL_ALERT_ADDRESS")
SEND_INTERNAL_NOTIFICATION_SUBMISSION_DAILY = os.getenv("SEND_INTERNAL_NOTIFICATION_SUBMISSION_DAILY", "0")

# Storage Directories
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

