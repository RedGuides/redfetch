"""Async HTTP utilities with retry and simple caching."""

# standard
import os
from typing import Any

# third-party
import httpx
from tenacity import (
    retry,
    stop_after_attempt,
    wait_exponential,
    retry_if_exception,
)

# local
from redfetch import cache
from redfetch import config

DEFAULT_BASE_URL = "https://www.redguides.com/community"
BASE_URL = os.environ.get("REDFETCH_BASE_URL", DEFAULT_BASE_URL)
# Manifest endpoint provided by the "Redbot - API Extensions" addon
MANIFEST_URL = f"{BASE_URL}/resources-manifest"

# Manifest cache: 60 seconds TTL
_MANIFEST_TTL_SECONDS = 60


def new_unauth_client() -> httpx.AsyncClient:
    """A client for third-party hosts without auth"""
    return httpx.AsyncClient(follow_redirects=True)


# A bad URL or a local protocol error should only fail that download.
_NO_CONNECTION = (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError)


def is_transient(exc: BaseException) -> bool:
    """Return whether to retry the request."""
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        return code >= 500 or code in (408, 429)
    return isinstance(exc, _NO_CONNECTION)


def trouble(exc: BaseException) -> str | None:
    """Classify connection failures and HTTP 5xx responses. Return None for other errors."""
    if isinstance(exc, _NO_CONNECTION):
        return "no_connection"
    if isinstance(exc, httpx.HTTPStatusError) and exc.response.is_server_error:
        return "server_error"
    return None


@retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=0.5, min=0.5, max=4),
    retry=retry_if_exception(is_transient),
    reraise=True,
)
async def get_json(client: httpx.AsyncClient, url: str, params: dict[str, Any] | None = None) -> dict:
    """GET JSON with retry on transient network errors and one rejected OAuth token."""
    response = await client.get(url, params=params, timeout=10.0)
    if response.status_code == 401:
        scheme, _, token = response.request.headers.get("Authorization", "").partition(" ")
        if scheme.lower() == "bearer" and token:
            # The server rejected a token our local expiry still trusts.
            from redfetch import auth  # lazy: auth imports this module

            auth.set_token_expiry("0")
            client.headers.update(await auth.get_api_headers())
            response = await client.get(url, params=params, timeout=10.0)
    response.raise_for_status()
    return response.json()


async def fetch_manifest_cached(client: httpx.AsyncClient) -> dict:
    """Fetch manifest with a 60-second cache."""
    disk_cache = cache.shared()
    manifest = disk_cache.get("manifest")
    if manifest:
        return manifest

    manifest = await get_json(client, MANIFEST_URL)
    disk_cache.set("manifest", manifest, expire=_MANIFEST_TTL_SECONDS)
    return manifest


async def _is_mq_down_async(client: httpx.AsyncClient) -> bool:
    url = "https://www.redguides.com/update/ready.json"
    try:
        data = await get_json(client, url)
        current_env = config.settings.ENV.lower()

        for env, status in data["Status"].items():
            if env.lower() == current_env:
                return status.lower() != "yes"

        print(f"Warning: {current_env} not found in status JSON.")
        return True
    except (KeyError, ValueError) as e:
        print(f"Error parsing status: {e}")
        return True


async def is_mq_down() -> bool:
    """Treat MQ as down unless the current client says "yes". HTTP errors propagate."""
    async with httpx.AsyncClient(timeout=10.0) as client:
        return await _is_mq_down_async(client)

