# core/config.py
import os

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
