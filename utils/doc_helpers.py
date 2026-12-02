from functools import lru_cache
from pathlib import Path
import base64

STATIC_IMAGES_DIR = Path(__file__).resolve().parent.parent / "static" / "images"

@lru_cache(maxsize=16)
def get_image_b64(filename: str) -> str:
    """Reads and base64-encodes an image, caching the result in memory."""
    file_path = STATIC_IMAGES_DIR / filename
    with open(file_path, "rb") as f:
        return base64.b64encode(f.read()).decode("utf-8")

# 1. For HTML / PDF templates:
def get_html_branding_context() -> dict:
    """Returns the variables expected by the receipt HTML template."""
    return {
        "header_logo": get_image_b64("BrinaBioPAYG.png"),
        "footer_logo": get_image_b64("BrinaMedical.png"),
    }

# 2. For Email attachments:
def build_inline_image_attachment(filename: str, content_id: str) -> dict:
    """Helper to structure an inline CID image attachment."""
    return {
        "filename": filename,
        "content_bytes_b64": get_image_b64(filename),
        "content_type": "image/png",
        "is_inline": True,
        "content_id": content_id,
    }

def get_email_branding_attachments() -> list[dict]:
    """Returns the common inline branding assets (logos, signatures)."""
    return [
        build_inline_image_attachment("BrinaBioPAYG.png", "brinabio_logo"),
        build_inline_image_attachment("BrinaMedical.png", "brina_medical_logo"),
        build_inline_image_attachment("PAYG_On-boarding_Team_Signature.png", "payg_sign"),
    ]
