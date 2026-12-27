# core/config.py
import os
import json

# ##########################
# 1. ENVIRONMENTAL VARIABLES
# ##########################

# General
ENVIRONMENT = os.getenv("ENVIRONMENT", "dev")
BASE_URL = os.getenv("BASE_URL", "https://brinabiopayg-api-dev.onrender.com").rstrip("/")
UNDER_MAINTENANCE = os.getenv("UNDER_MAINTENANCE", "0") == "1"
DATA_DIR = os.getenv("RENDER_DATA_DIRECTORY", "/var/data")

print(f"[ENVIRONMENT DETECTED] Server running in '{ENVIRONMENT.upper()}' mode", flush=True)

# Portal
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

# ######################################
# 2. Base & Config Directories and Files
# ######################################

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_DIR = os.path.join(BASE_DIR, "config")

# Config Files
CLIENT_MAP_FILE = os.path.join(CONFIG_DIR, CLIENT_MAP_FILENAME)
BROKER_MAP_FILE = os.path.join(CONFIG_DIR, BROKER_MAP_FILENAME)
VERSION_FILE_PATH = os.path.join(CONFIG_DIR, "version.json")
SECTION_CATALOG = os.path.join(CONFIG_DIR, "section_catalog.json")
ODOO_SYSTEM_PARAMETER_JSON = os.path.join(CONFIG_DIR, "odoo_system_parameters.json")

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

# #########################################################################################
# 3. Import from Odoo Helper to dynamically update parameters to set defaults in JSON file
# #########################################################################################

from services.odoo_helpers import (
    load_all_odoo_params,
    get_odoo_param,
    sync_system_params_from_seed,
)

# ##############################################
# 4. Odoo parameters
# ##############################################

# Update Odoo parameters from odoo_system_parameters.json
sync_system_params_from_seed()

# Load the updated parameters
load_all_odoo_params(prefix="payg.")

# Portal Authentication Settings
PORTAL_SESSION_SECRET = get_odoo_param("payg.portal_session_secret", default="not_set")
PORTAL_TOKEN_EXPIRY_HOURS = int(get_odoo_param("payg.portal_token_expiry_hours", default=12))
PORTAL_SESSION_TIMEOUT_MINUTES = int(get_odoo_param("payg.portal_session_timeout_minutes", default=30))

# M365 Email settings
M365_CLIENT_ID = get_odoo_param("payg.M365_client_id", default="not_set")
M365_TENANT_ID = get_odoo_param("payg.M365_tenant_id", default="not_set")

# Email Default Settings
DEFAULT_SENDER_DISPLAY_NAME = get_odoo_param("payg.default_sender_display_name", default="PAYG On-boarding Team")
DEFAULT_NOREPLY_EMAIL = get_odoo_param("payg.default_noreply_email", default="noreply@brinamedical.com")

# Portal Settings
PORTAL_COOKIE_NAME = get_odoo_param("payg.portal_cookie_name", default="payg_portal_session")

# Odoo Model Names
VERSION_MODEL = get_odoo_param("payg.version_model", default="x_payg_version")
PORTAL_USER_MODEL = get_odoo_param("payg.portal_user_model", default="x_payg_portal_users")

# Email Notification Settings
DAILY_DIGEST_RECIPIENT_EMAIL = get_odoo_param("payg.daily_digest_recipient_email", default="odoo@brinamedical.com")
SUBMISSION_NOTIFICATION_INTERNAL_RECIPIENT_EMAIL = get_odoo_param("payg.submission_notification_internal_recipient_email", default="odoo@brinamedical.com")
SEND_INTERNAL_SUBMISSION_NOTIFICATION = int(get_odoo_param("payg.send_internal_submission_notification", default=1))
SEND_SUBMISSION_DAILY_DIGEST = int(get_odoo_param("payg.send_submission_daily_digest", default=1))

# Processing Stages
SUBMISSION_RECEIVED_STAGE_ORDER = int(get_odoo_param("payg.submission_received_stage_order", default=10))

# Other
DAILY_DIGEST_TIME_GMT = get_odoo_param("payg.daily_digest_time_gmt", default="7:00")





