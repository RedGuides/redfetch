"""Local API for the RedGuides.com web interface."""

import asyncio
import logging
import sqlite3
import webbrowser
from typing import Any

from aiohttp import web

from redfetch import config
from redfetch import servers
from redfetch import store
from redfetch import sync
from redfetch.sync_types import SyncOutcome, reason_message

log = logging.getLogger(__name__)


REDGUIDES_ORIGIN = "https://www.redguides.com"


@web.middleware
async def cors_middleware(request: web.Request, handler):
    """Simple CORS middleware allowing RedGuides origin."""
    if request.method == "OPTIONS":
        resp = web.Response(status=204)
    else:
        resp = await handler(request)

    resp.headers["Access-Control-Allow-Origin"] = REDGUIDES_ORIGIN
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type"
    resp.headers["Access-Control-Allow-Credentials"] = "true"
    return resp


async def _get_root_version_local_async(db_name: str, resource_id: str) -> int | None:
    """Async helper to fetch root version_local for a tracked root install target."""
    db_path = store.get_db_path(db_name)
    try:
        return await store.fetch_root_version_local(
            db_path, resource_id, servers.active_server_slug(config.settings.ENV)
        )
    except sqlite3.OperationalError as e:
        if "no such table" in str(e):
            # Table doesn't exist yet; treat as not installed
            return None
        log.error("Database error during health check: %s", e, exc_info=True)
        raise


async def handle_health(request: web.Request) -> web.Response:
    db_name = request.app["db_name"]

    resource_id = request.query.get("resource_id")
    remote_version_str = request.query.get("remote_version")

    if resource_id and remote_version_str is not None:
        try:
            remote_version = int(remote_version_str)
        except ValueError:
            return web.json_response({"success": False, "message": "Invalid remote_version"}, status=400)

        try:
            version_local = await _get_root_version_local_async(db_name, resource_id)
        except Exception:
            return web.json_response({"success": False, "message": "Database error"}, status=500)

        if version_local is None:
            return web.json_response({"action": "install"})
        elif version_local < remote_version:
            return web.json_response({"action": "update"})
        else:
            return web.json_response({"action": "re-install"})

    return web.json_response({"status": "up"})


def _failure_message(outcome: SyncOutcome) -> str:
    """Says why an install failed."""
    plan = outcome.execution_plan  # None when the run was cancelled
    for action in plan.actions.values() if plan else ():
        if action.action == "block":
            return reason_message(action.reason)
    return "Download failed due to internal error."


async def handle_download(request: web.Request) -> web.Response:
    app = request.app
    db_name = app["db_name"]
    headers = app["headers"]

    try:
        payload: dict[str, Any] = await request.json()
    except Exception:
        return web.json_response({"success": False, "message": "JSON body is required."}, status=400)

    resource_id = payload.get("resource_id")
    if resource_id is None:
        return web.json_response({"success": False, "message": "Resource ID is required."}, status=400)

    try:
        resource_id_str = str(resource_id)
        db_path = store.get_db_path(db_name)
        outcome = await sync.run_sync(db_path, headers, resource_ids=[resource_id_str])
        if outcome.success:
            return web.json_response({"success": True, "message": "Download completed successfully."})
        if outcome.status == "busy":
            return web.json_response(
                {"success": False, "message": "Another update is already in progress; please retry shortly."},
                status=503, headers={"Retry-After": "5"},
            )
        return web.json_response({"success": False, "message": _failure_message(outcome)}, status=500)
    except Exception as e:
        log.error("Error during download: %s", e, exc_info=True)
        return web.json_response({"success": False, "message": f"Download failed: {e}"}, status=500)


async def handle_download_watched(request: web.Request) -> web.Response:
    app = request.app
    db_name = app["db_name"]
    headers = app["headers"]

    try:
        db_path = store.get_db_path(db_name)
        outcome = await sync.run_sync(db_path, headers)
        if outcome.success:
            return web.json_response(
                {"success": True, "message": "All watched resources downloaded successfully."}
            )
        if outcome.status == "busy":
            return web.json_response(
                {"success": False, "message": "Another update is already in progress; please retry shortly."},
                status=503, headers={"Retry-After": "5"},
            )
        return web.json_response(
            {"success": False, "message": "Download of one or more resources failed."}, status=500
        )
    except Exception as e:
        log.error("Error during download of watched resources: %s", e, exc_info=True)
        return web.json_response({"success": False, "message": f"Download failed: {e}"}, status=500)


async def handle_reset_download_date(request: web.Request) -> web.Response:
    app = request.app
    db_name = app["db_name"]

    try:
        payload: dict[str, Any] = await request.json()
    except Exception:
        return web.json_response({"success": False, "message": "JSON body is required."}, status=400)

    resource_id = payload.get("resource_id")
    if not resource_id:
        return web.json_response({"success": False, "message": "Resource ID is required."}, status=400)

    try:
        int(str(resource_id))
    except ValueError:
        return web.json_response({"success": False, "message": "Invalid resource ID format."}, status=400)

    def _reset() -> bool:
        try:
            with store.get_db_connection(db_name) as conn:
                cursor = conn.cursor()
                store.reset_versions_for_resource(
                    cursor, str(resource_id), servers.active_server_slug(config.settings.ENV)
                )
                conn.commit()
            return True
        except Exception as e:
            log.error("Error during resetting download date: %s", e, exc_info=True)
            return False

    ok = await asyncio.to_thread(_reset)
    if ok:
        return web.json_response({"success": True, "message": "Download date reset successfully."})
    return web.json_response({"success": False, "message": "Reset failed."}, status=500)


async def handle_category_map(request: web.Request) -> web.Response:
    category_map = request.app["category_map"]
    return web.json_response(list(category_map.keys()))


async def handle_special_resource_ids(request: web.Request) -> web.Response:
    special_resources = config.active_settings().SPECIAL_RESOURCES
    return web.json_response([int(rid) for rid, d in special_resources.items() if d.get('opt_in', False)])


async def create_app(
    db_name: str,
    headers: dict,
    category_map,
) -> web.Application:
    """Create the aiohttp application for the RedGuides interface."""
    app = web.Application(middlewares=[cors_middleware])

    app["db_name"] = db_name
    app["headers"] = headers
    app["category_map"] = category_map

    app.router.add_get("/health", handle_health)
    app.router.add_post("/download", handle_download)
    app.router.add_post("/download-watched", handle_download_watched)
    app.router.add_post("/reset-download-date", handle_reset_download_date)
    app.router.add_get("/category-map", handle_category_map)
    app.router.add_get("/special-resource-ids", handle_special_resource_ids)

    return app


async def run_server_async(
    db_name: str,
    headers: dict,
    category_map,
) -> None:
    """Run the interface server until cancelled."""
    app = await create_app(db_name, headers, category_map)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 7734)
    await site.start()

    webbrowser.open_new("https://www.redguides.com/cookie/set_marker.php")
    log.info("Server starting. Browse resources on https://www.redguides.com/community/resources")

    try:
        # Wait indefinitely until the task is cancelled by the caller (CLI or TUI).
        await asyncio.Event().wait()
    except asyncio.CancelledError:
        log.info("Server task cancelled, shutting down...")
    finally:
        await runner.cleanup()
        log.info("Server stopped.")

