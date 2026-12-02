# services/utils.py

import base64
from fastapi import Request
import weasyprint


def get_client_ip(request: Request) -> str:
    """Extracts client IP, respecting Render/proxy x-forwarded-for headers."""
    forwarded_for = request.headers.get("x-forwarded-for")
    if forwarded_for:
        return forwarded_for.split(",")[0].strip()
    return request.client.host if request.client else "Unknown"


def parse_user_agent(user_agent: str) -> str:
    """Parses raw user-agent string into readable Browser on OS format."""
    if not user_agent:
        return "Unknown Device"

    browser = "Unknown Browser"
    operating_system = "Unknown OS"

    if "Edg/" in user_agent:
        browser = "Microsoft Edge"
    elif "Chrome/" in user_agent:
        browser = "Google Chrome"
    elif "Firefox/" in user_agent:
        browser = "Mozilla Firefox"
    elif "Safari/" in user_agent and "Chrome/" not in user_agent:
        browser = "Safari"

    if "Windows NT 10.0" in user_agent:
        operating_system = "Windows 10/11"
    elif "Android" in user_agent:
        operating_system = "Android"
    elif "iPhone" in user_agent:
        operating_system = "iPhone"
    elif "iPad" in user_agent:
        operating_system = "iPad"
    elif "Mac OS X" in user_agent:
        operating_system = "macOS"

    return f"{browser} on {operating_system}"


def load_image_b64(path: str) -> str:
    """Loads a local file and returns its Base64 string."""
    with open(path, "rb") as f:
        return base64.b64encode(f.read()).decode("utf-8")


def generate_email_pdf(email_html: str, logo1_b64: str, logo2_b64: str, logo3_b64: str) -> str:
    """Replaces CID tags with Base64 URIs and renders the email snapshot to PDF."""
    pdf_html = email_html.replace(
        'src="cid:brinabio_logo"', f'src="data:image/png;base64,{logo1_b64}"'
    ).replace(
        'src="cid:brina_medical_logo"', f'src="data:image/png;base64,{logo2_b64}"'
    ).replace(
        'src="cid:payg_sign"', f'src="data:image/png;base64,{logo3_b64}"'
    )

    pdf_style = """
    <style>
        @page {
            size: A4 portrait;
            margin: 12mm 15mm;
        }
    </style>
    """

    if "</head>" in pdf_html:
        pdf_html = pdf_html.replace("</head>", f"{pdf_style}</head>")
    else:
        pdf_html = f"{pdf_style}{pdf_html}"

    pdf_bytes = weasyprint.HTML(string=pdf_html).write_pdf()
    return base64.b64encode(pdf_bytes).decode("utf-8")
