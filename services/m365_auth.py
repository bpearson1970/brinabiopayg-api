import os
import msal

from core.config import 
    M365_CLIENT_ID, 
    M365_TENANT_ID,
    RENDER_SECRET_PATH,
    M365_TOKEN_FILE

RENDER_SECRET_PATH = "/etc/secrets/m365_token.json"
LOCAL_TOKEN_PATH = "m365_token.json"

if os.path.exists(RENDER_SECRET_PATH):
    TOKEN_CACHE_FILE = RENDER_SECRET_PATH
else:
    TOKEN_CACHE_FILE = os.getenv("M365_TOKEN_CACHE", LOCAL_TOKEN_PATH)

DEFAULT_SCOPES = ["Mail.Send"]
AUTHORITY = f"https://login.microsoftonline.com/{M365_TENANT_ID}"


def get_access_token(scopes: list[str] = None) -> str:
    """
    Acquires an access token silently using the cached refresh token.
    Works seamlessly on both local development and Render secret mounts.
    """
    if scopes is None:
        scopes = DEFAULT_SCOPES

    if not os.path.exists(TOKEN_CACHE_FILE):
        raise FileNotFoundError(
            f"M365 token cache file not found at: {TOKEN_CACHE_FILE}. "
            "Verify Render Secret File or local token existence."
        )

    cache = msal.SerializableTokenCache()
    with open(TOKEN_CACHE_FILE, "r") as f:
        cache.deserialize(f.read())

    app = msal.PublicClientApplication(
        M365_CLIENT_ID,
        authority=AUTHORITY,
        token_cache=cache
    )

    accounts = app.get_accounts()
    if not accounts:
        raise RuntimeError("No accounts found in M365 token cache. Re-authentication required.")

    result = app.acquire_token_silent(scopes, account=accounts[0])

    if cache.has_state_changed:
        try:
            with open(TOKEN_CACHE_FILE, "w") as f:
                f.write(cache.serialize())
        except OSError:
            pass  # Render mounts are read-only; safely ignore

    if result and "access_token" in result:
        return result["access_token"]
    else:
        raise RuntimeError(f"Could not acquire M365 token silently: {result}")
