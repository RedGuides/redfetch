"""redfetch supports two auth modes:

- API key (via REDGUIDES_API_KEY env var)
- XenForo 2.3 native OAuth2
"""

# standard
import base64
import hashlib
import asyncio
import os
import secrets
import time
import webbrowser
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qsl, urlencode, urlparse

# third-party
import httpx
import keyring
from keyring.errors import NoKeyringError, PasswordDeleteError

# Local
from redfetch import cache
from redfetch import config
from redfetch import meta
from redfetch import net

# Constants
KEYRING_SERVICE_NAME = "redfetch"
BASE_URL = net.BASE_URL

AUTHORIZATION_ENDPOINT = f"{BASE_URL}/oauth2/authorize"
TOKEN_ENDPOINT = f"{BASE_URL}/api/oauth2/token"

# Must match the redirect URI registered with RedGuides.
DEFAULT_REDIRECT_URI = "http://127.0.0.1:62897/"
DEFAULT_LOOPBACK_PORT = 62897
_REFRESH_CODE_VERIFIER = "refresh"  # XF 2.3 requires a non-empty code_verifier even for refresh (public clients)


def _get_setting(key: str, default=None):
    """Read REDFETCH_* directly when running without Dynaconf."""
    if config.settings is None:
        return os.environ.get(f"REDFETCH_{key}") or default
    val = config.settings.get(key, default)
    return default if val in ("", None) else val


# Only the username and expiry go in the disk cache. Tokens stay in the keyring.

def set_username(username: str) -> None:
    cache.shared().set('username', username)


def get_username_from_cache() -> str | None:
    return cache.shared().get('username')


def set_token_expiry(expires_at: str) -> None:
    cache.shared().set('expires_at', expires_at)


def get_token_expiry() -> str | None:
    return cache.shared().get('expires_at')


class OAuthCallbackHandler(BaseHTTPRequestHandler):
    """Handle the browser redirect from RedGuides."""

    def log_message(self, format, *args):  # noqa: A002 (shadowing built-in 'format')
        # The callback URL contains the authorization code.
        return

    def do_GET(self):
        query = dict(parse_qsl(urlparse(self.path).query))

        error = query.get("error")
        error_description = query.get("error_description")
        code = query.get("code")
        state = query.get("state")

        # Ignore unrelated browser requests such as /favicon.ico.
        if not error and (not code or not state):
            self.send_response(404)
            self.send_header("Content-type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Waiting for OAuth response...")
            return

        if error:
            self.server.error = f"{error} {error_description or ''}".strip()
            self.send_response(200)
            self.send_header("Content-type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Sign-in failed. Return to redfetch for details.")
            return

        self.server.code = code
        self.server.state = state
        self.send_response(200)
        self.send_header("Content-type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"You can close this tab and return to redfetch.")


def first_authorization(client_id: str, client_secret: str | None, *, scope: str, redirect_uri: str) -> None:
    """Perform auth via browser and cache tokens.

    Uses Authorization Code + PKCE (S256) as required by XF for public clients.
    """
    # Step 1: Generate PKCE + state, then build the authorize URL
    state = secrets.token_urlsafe(32)
    code_verifier = secrets.token_urlsafe(32) 
    code_challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(code_verifier.encode("ascii")).digest())
        .decode("ascii")
        .rstrip("=")
    )

    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": scope or "",
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    auth_url = f"{AUTHORIZATION_ENDPOINT}?{urlencode(params)}"

    # Step 2: Open the authorize URL in the user's browser
    try:
        success = webbrowser.open(auth_url)
        if success:
            print("Sign in to RedGuides in your browser and authorize redfetch.")
        else:
            raise RuntimeError("Browser could not be opened.")
    except Exception:
        print("Couldn't open your browser.")
        print("Open this link to authorize redfetch:")
        print(auth_url)

    # Step 3: Wait for the authorization code via the loopback redirect
    authorization_code = run_server(expected_state=state, redirect_uri=redirect_uri)

    # Step 4: Exchange the authorization code for tokens
    payload = {
        "client_id": client_id,
        "grant_type": "authorization_code",
        "redirect_uri": redirect_uri,
        "code": authorization_code,
        "code_verifier": code_verifier,
    }
    if client_secret:
        payload["client_secret"] = client_secret

    headers = {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"}
    response = httpx.post(TOKEN_ENDPOINT, headers=headers, data=payload, timeout=10.0)
    if not response.is_success:
        details = response.text.strip()
        if details:
            raise RuntimeError(f"Failed to retrieve tokens.\n{details}")
        raise RuntimeError("Failed to retrieve tokens.")

    token_data = response.json()
    if token_data.get("error"):
        raise RuntimeError(
            f"OAuth token error: {token_data.get('error')} {token_data.get('error_description', '')}".strip()
        )

    # Step 5: Cache tokens and basic user info
    store_tokens_in_keyring(token_data)
    print("Sign in successful and tokens cached.")

    # A username lookup failure shouldn't invalidate a successful login.
    with suppress(Exception):
        _cache_user_info(token_data.get("access_token"))


def _cache_user_info(access_token: str | None) -> None:
    """Cache the username from /api/me."""
    if not access_token:
        return
    headers = {"Authorization": f"Bearer {access_token}"}
    resp = httpx.get(f"{BASE_URL}/api/me", headers=headers, timeout=10.0)
    resp.raise_for_status()
    data = resp.json()
    me = data.get("me") or {}
    if me.get("username"):
        set_username(str(me["username"]))


def authorize():
    if os.environ.get('REDGUIDES_API_KEY'):
        return

    client_id = _get_setting("OAUTH_CLIENT_ID")
    client_secret = _get_setting("OAUTH_CLIENT_SECRET", "")  # optional (confidential clients only)
    scope = _get_setting("OAUTH_SCOPE", "user:read resource:read resource:write attachment:write")
    redirect_uri = _get_setting("OAUTH_REDIRECT_URI", DEFAULT_REDIRECT_URI)

    if not client_id:
        raise RuntimeError("OAuth client is not configured.")

    data = get_cached_tokens()

    if data.get("access_token") and token_is_valid():
        return

    if data.get("refresh_token"):
        print("Attempting to refresh access token...")
        if refresh_token(client_id, client_secret, redirect_uri=redirect_uri):
            print("Token refreshed successfully.")
            return

    print("Opening RedGuides in your browser...")
    first_authorization(client_id, client_secret, scope=scope, redirect_uri=redirect_uri)


def _port_from_redirect_uri(redirect_uri: str) -> int:
    try:
        parsed = urlparse(redirect_uri)
        if parsed.port:
            return int(parsed.port)
    except Exception:
        pass
    return DEFAULT_LOOPBACK_PORT


def run_server(*, expected_state: str, redirect_uri: str, timeout_seconds: int = 300) -> str:
    """Start a loopback HTTP server and wait for XF's OAuth redirect."""
    port = _port_from_redirect_uri(redirect_uri)
    server_address = ("127.0.0.1", port)
    httpd = HTTPServer(server_address, OAuthCallbackHandler)
    httpd.timeout = 5  # allow periodic timeout checks
    httpd.code = None
    httpd.state = None
    httpd.error = None

    start = time.time()
    while True:
        if httpd.error:
            raise RuntimeError(f"RedGuides sign-in failed: {httpd.error}")
        if httpd.code:
            break
        if time.time() - start > timeout_seconds:
            raise TimeoutError("Timed out waiting for RedGuides OAuth response. Restart redfetch to try again.")
        httpd.handle_request()

    if httpd.state != expected_state:
        raise RuntimeError("The OAuth state didn't match this sign-in request.")

    return httpd.code


def store_tokens_in_keyring(data):
    """Store OAuth tokens securely in keyring; store non-secrets in disk cache."""
    keyring.set_password(KEYRING_SERVICE_NAME, "access_token", data["access_token"])
    keyring.set_password(KEYRING_SERVICE_NAME, "refresh_token", data["refresh_token"])
    
    expires_at = time.time() + int(data.get("expires_in", 0) or 0)
    set_token_expiry(str(expires_at))


def refresh_token(client_id: str, client_secret: str | None, *, redirect_uri: str) -> bool:
    """Renew the saved login. False means RedGuides turned it down; httpx.HTTPError means it couldn't be asked."""
    refresh_token_value = keyring.get_password(KEYRING_SERVICE_NAME, "refresh_token")
    if not refresh_token_value:
        return False

    payload = {
        "client_id": client_id,
        "grant_type": "refresh_token",
        "redirect_uri": redirect_uri,
        "refresh_token": refresh_token_value,
        # XF 2.3 requires code_verifier for public clients even on refresh. A static non-empty value works.
        "code_verifier": _REFRESH_CODE_VERIFIER,
    }
    if client_secret:
        payload["client_secret"] = client_secret

    headers = {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"}
    response = httpx.post(TOKEN_ENDPOINT, headers=headers, data=payload, timeout=10.0)
    if response.is_server_error:
        response.raise_for_status()  # RedGuides is failing, which says nothing about the login
    if not response.is_success:
        print("Failed to refresh access token.")
        print(response.text)
        return False

    new_token_data = response.json()
    if new_token_data.get("error"):
        print(f"OAuth token error: {new_token_data.get('error')} {new_token_data.get('error_description', '')}".strip())
        return False

    store_tokens_in_keyring(new_token_data)
    return True


def token_is_valid():
    """Check if the access token is still valid."""
    expires_at = get_token_expiry()
    # 5-minute buffer
    return bool(expires_at) and time.time() < float(expires_at) - 300


def get_cached_tokens():
    """Retrieve cached OAuth tokens from keyring and non-secrets from disk cache."""
    data = {}
    data["access_token"] = keyring.get_password(KEYRING_SERVICE_NAME, "access_token")
    data["refresh_token"] = keyring.get_password(KEYRING_SERVICE_NAME, "refresh_token")
    data["username"] = get_username_from_cache()
    return data


def logout():
    """Clear stored credentials."""
    keyring_credentials = ["access_token", "refresh_token", "api_key"]
    legacy_credentials = ["user_id", "username", "expires_at"]

    for credential in keyring_credentials + legacy_credentials:
        with suppress(PasswordDeleteError):
            keyring.delete_password(KEYRING_SERVICE_NAME, credential)

    with suppress(Exception):  # cache cleanup must not block logout
        cache.clear()


# ---------------------------------------------------------------------------
# API identity resolution
# ---------------------------------------------------------------------------

async def fetch_me(client: httpx.AsyncClient) -> dict | None:
    """Fetch current user info from /api/me."""
    url = f'{BASE_URL}/api/me'
    try:
        data = await net.get_json(client, url)
        return {
            'user_id': str(data['me']['user_id']),
            'username': data['me']['username']
        }
    except Exception as e:
        if net.trouble(e):
            raise  # An outage doesn't mean the credentials are invalid.
        print(f"Couldn't get your RedGuides account details: {e}")
        return None


async def fetch_user_id_from_api(api_key):
    """Fetch user_id using the API key."""
    async with httpx.AsyncClient(headers={'XF-Api-Key': api_key}, http2=True) as client:
        me = await fetch_me(client)
    if me:
        return me['user_id']
    return None


async def fetch_username(api_key, cache=True):
    """Fetch username via API key; caches username."""
    async with httpx.AsyncClient(headers={'XF-Api-Key': api_key}, http2=True) as client:
        me = await fetch_me(client)
    if me:
        if cache:
            set_username(me['username'])
        return me['username']
    return "Unknown"


def has_stored_credentials() -> bool:
    """Check for a saved login or API key without contacting RedGuides."""
    if os.environ.get('REDGUIDES_API_KEY'):
        return True
    return bool(
        keyring.get_password(KEYRING_SERVICE_NAME, "access_token")
        or keyring.get_password(KEYRING_SERVICE_NAME, "refresh_token")
    )


async def get_api_headers():
    """Use REDGUIDES_API_KEY if set, otherwise use the saved OAuth login."""
    api_key = os.environ.get('REDGUIDES_API_KEY')
    if api_key:
        headers = {'XF-Api-Key': api_key}
        user_id = os.environ.get('REDGUIDES_USER_ID')
        if not user_id:
            user_id = await fetch_user_id_from_api(api_key)
            if not user_id:
                raise RuntimeError("Couldn't get your RedGuides user ID with this API key.")
        headers['XF-Api-User'] = str(user_id)
        return headers

    access_token = keyring.get_password(KEYRING_SERVICE_NAME, "access_token")
    refresh_tok = keyring.get_password(KEYRING_SERVICE_NAME, "refresh_token")

    if access_token or refresh_tok:
        if access_token and token_is_valid():
            return {"Authorization": f"Bearer {access_token}"}

        if refresh_tok:
            client_id = _get_setting("OAUTH_CLIENT_ID")
            client_secret = _get_setting("OAUTH_CLIENT_SECRET", "")
            redirect_uri = _get_setting("OAUTH_REDIRECT_URI", DEFAULT_REDIRECT_URI)

            if not client_id:
                raise RuntimeError("OAuth client is not configured.")

            refreshed = await asyncio.to_thread(
                refresh_token,
                str(client_id),
                str(client_secret or ""),
                redirect_uri=str(redirect_uri),
            )
            if refreshed:
                access_token = keyring.get_password(KEYRING_SERVICE_NAME, "access_token")
                if access_token:
                    return {"Authorization": f"Bearer {access_token}"}

            raise RuntimeError("OAuth token refresh failed. Restart redfetch to sign in again.")

        raise RuntimeError("OAuth access token is expired and no refresh token is available. Please sign in again.")

    raise RuntimeError(
        "Sign in to RedGuides or set REDGUIDES_API_KEY (and optionally REDGUIDES_USER_ID)."
    )


async def get_username():
    """Fetch the username from the environment variable, disk cache, or API."""
    username = os.environ.get('REDFETCH_USERNAME')
    if username:
        return username

    username = get_username_from_cache()
    if username:
        return username

    api_key = os.environ.get('REDGUIDES_API_KEY')
    if api_key:
        username = await fetch_username(api_key)
        if username != "Unknown":
            return username
        raise RuntimeError("Couldn't get your RedGuides username with this API key.")

    access_token = keyring.get_password(KEYRING_SERVICE_NAME, "access_token")
    refresh_tok = keyring.get_password(KEYRING_SERVICE_NAME, "refresh_token")
    if access_token or refresh_tok:
        headers = await get_api_headers()
        async with httpx.AsyncClient(headers=headers, http2=True) as client:
            me = await fetch_me(client)
        if me and me.get("username"):
            set_username(me["username"])
            return me["username"]
        raise RuntimeError("Couldn't get your RedGuides username with your current OAuth token.")

    raise RuntimeError("Username not found. Sign in to RedGuides or set REDGUIDES_API_KEY.")


def initialize_keyring():
    if os.environ.get('REDGUIDES_API_KEY'):
        return
    
    try:
        # Check the keyring before asking the user to sign in.
        keyring.get_password('test_service', 'test_user')
    except (NoKeyringError, ModuleNotFoundError):
        raise RuntimeError(
            "redfetch couldn't find a keyring to save your login.\n\n"
            "Run this command to install keyrings.alt:\n"
            f"    {meta.keyrings_alt_install_command()}\n\n"
            "Then restart redfetch."
        )
    except Exception as e:
        raise RuntimeError(f"Couldn't open the system keyring: {e}") from e


if __name__ == "__main__":
    initialize_keyring()
    if not os.environ.get("REDGUIDES_API_KEY"):
        if config.settings is None:
            config.initialize_config()
    authorize()
