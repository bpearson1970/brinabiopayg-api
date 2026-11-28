import requests
from services.m365_auth import get_access_token

GRAPH_ENDPOINT = "https://graph.microsoft.com/v1.0/me/sendMail"

def send_email_with_pdf(
    to_email: str,
    subject: str,
    html_content: str,
    pdf_base64: str,
    pdf_filename: str = "PAYG_Onboarding_Summary.pdf"
) -> dict:
    """
    Sends an email with an attached PDF using Microsoft Graph API.
    """
    token = get_access_token(["Mail.Send"])

    payload = {
        "message": {
            "subject": subject,
            "body": {
                "contentType": "HTML",
                "content": html_content
            },
            "toRecipients": [
                {"emailAddress": {"address": to_email}}
            ],
            "attachments": [
                {
                    "@odata.type": "#microsoft.graph.fileAttachment",
                    "name": pdf_filename,
                    "contentType": "application/pdf",
                    "contentBytes": pdf_base64
                }
            ]
        },
        "saveToSentItems": "true"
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
