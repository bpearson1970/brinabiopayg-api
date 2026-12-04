from typing import Optional, List
import requests
from services.m365_auth import get_access_token
from pathlib import Path
from jinja2 import Environment, FileSystemLoader

GRAPH_ENDPOINT = "https://graph.microsoft.com/v1.0/me/sendMail"

# Points to your project's templates directory
TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"
jinja_env = Environment(loader=FileSystemLoader(str(TEMPLATES_DIR)), autoescape=True)

# Default sender details (fallback if not specified)
DEFAULT_SENDER_DISPLAY_NAME = "PAYG On-boarding Team"
DEFAULT_NOREPLY_EMAIL = "noreply@brinamedical.com"

def render_email_template(template_name: str, context: dict) -> str:
    template = jinja_env.get_template(template_name)
    return template.render(context)

def send_email_with_attachments(
    to_email: str,
    subject: str,
    html_content: str,
    attachments: Optional[List[dict]] = None,
    cc_email: Optional[str] = None,
    sender_name: Optional[str] = None,
    sender_email: Optional[str] = None
) -> dict:
    """
    Sends an email with optional attachments and CC recipient using Microsoft Graph API.
    
    attachments argument format:
    [
        {"filename": "doc1.pdf", "content_bytes_b64": "<base64_string>"},
        {"filename": "doc2.pdf", "content_bytes_b64": "<base64_string>"}
    ]
    """
    token = get_access_token(["Mail.Send", "Mail.Send.Shared"])

    active_sender_name = sender_name or DEFAULT_SENDER_DISPLAY_NAME
    active_sender_email = sender_email or DEFAULT_NOREPLY_EMAIL

    # When sending as a specific/shared mailbox in Microsoft Graph:
    # If using app credentials: https://graph.microsoft.com/v1.0/users/{mailbox}/sendMail
    # If using delegated /me: fallback endpoint
    if sender_email:
        endpoint = f"https://graph.microsoft.com/v1.0/users/{active_sender_email}/sendMail"
    else:
        endpoint = "https://graph.microsoft.com/v1.0/me/sendMail"
    
    message = {
        "subject": subject,
        # Sender alias and display name
        "from": {
            "emailAddress": {
                "name": active_sender_name,
                "address": active_sender_email
            }
        },
        # If recipient hits Reply, routes to unmonitored inbox
        "replyTo": [
            {
                "emailAddress": {
                    "name": active_sender_name,
                    "address": active_sender_email
                }
            }
        ],
        
        "body": {
            "contentType": "HTML",
            "content": html_content
        },
        "toRecipients": [
            {"emailAddress": {"address": to_email.strip()}}
        ]
    }

    # Add CC if supplied
    if cc_email and cc_email.strip():
        message["ccRecipients"] = [
            {"emailAddress": {"address": cc_email.strip()}}
        ]

    # Format attachments for Microsoft Graph API
    if attachments:
        graph_attachments = []
        for att in attachments:
            b64_str = att["content_bytes_b64"]
            if isinstance(b64_str, bytes):
                b64_str = b64_str.decode("utf-8")

            # 1. Allow dynamic contentType (defaulting to application/pdf)
            attachment_obj = {
                "@odata.type": "#microsoft.graph.fileAttachment",
                "name": att["filename"],
                "contentType": att.get("content_type", "application/pdf"),
                "contentBytes": b64_str
            }

            # 2. NEW: If marked as inline, attach contentId and isInline flag
            if att.get("is_inline"):
                attachment_obj["isInline"] = True
                attachment_obj["contentId"] = att["content_id"]

            graph_attachments.append(attachment_obj)

        message["attachments"] = graph_attachments

    payload = {
        "message": message,
        "saveToSentItems": True
    }

    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json"
    }

    response = requests.post(GRAPH_ENDPOINT, headers=headers, json=payload)

    if response.status_code == 202:
        return {"success": True, "message": f"Email successfully dispatched to {to_email}"}
    else:
        return {
            "success": False,
            "status_code": response.status_code,
            "error": response.text
        }
