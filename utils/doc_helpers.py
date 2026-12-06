from functools import lru_cache
from pathlib import Path
import json
import base64

PROJECT_ROOT = Path(__file__).resolve().parent.parent
STATIC_IMAGES_DIR = PROJECT_ROOT / "static" / "images"
CONFIG_FILE = PROJECT_ROOT / "config" / "branding.json"  # adjust if kept elsewhere

@lru_cache(maxsize=1)
def _load_branding_config() -> dict:
    """Reads and parses the branding JSON configuration once."""
    with open(CONFIG_FILE, "r", encoding="utf-8") as f:
        return json.load(f)
        
@lru_cache(maxsize=16)
def get_image_b64(filename: str) -> str:
    """Reads and base64-encodes an image, caching the result in memory."""
    file_path = STATIC_IMAGES_DIR / filename
    with open(file_path, "rb") as f:
        return base64.b64encode(f.read()).decode("utf-8")

# 1. For HTML / PDF templates:
def get_html_branding_context() -> dict:
    """Dynamically builds the dictionary for HTML/PDF templates from JSON."""
    config = _load_branding_config()
    
    # Loops through key/value pairs: {"header_logo": "...", "footer_logo": "..."}
    return {
        template_var: get_image_b64(filename)
        for template_var, filename in config.get("html_context", {}).items()
    }

# 2. For Email attachments:
def get_email_branding_attachments() -> list[dict]:
    """Dynamically builds the CID attachment list from JSON."""
    config = _load_branding_config()
    attachments = []

    # Loops through each attachment entry in the JSON
    for item in config.get("email_attachments", []):
        attachments.append({
            "filename": item["filename"],
            "content_bytes_b64": get_image_b64(item["filename"]),
            "content_type": item.get("content_type", "image/png"),
            "is_inline": True,
            "content_id": item["content_id"],
        })

    return attachments
