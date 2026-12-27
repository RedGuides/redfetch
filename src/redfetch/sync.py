from __future__ import annotations

# standard
import asyncio
import os
from collections import Counter

# third-party
import httpx
import yaml
from filelock import FileLock, Timeout
from platformdirs import user_data_dir

# local
from redfetch import api
from redfetch import config
from redfetch import net
from redfetch import servers
from redfetch import store
from redfetch import sync_discovery
from redfetch import sync_executor
from redfetch import sync_planner
from redfetch import sync_remote
from redfetch import utils
from redfetch.sync_types import (
    ExecutionPlan,
    ExecutionResult,
    LocalSnapshot,
    PLAN_REASON_META,
    PreparedSync,
    SyncEventCallback,
    SyncOutcome,
    make_root_target_key,
    reason_message,
)


_sync_lock: asyncio.Lock | None = None
_file_lock: FileLock | None = None

# For a run that had nothing to install and nothing installed.
NOTHING_TO_UPDATE = "Nothing to update yet. Turn on maps in Settings, or watch a UI on RedGuides."


def _process_lock() -> FileLock:
    """Cross-process sync guard; the OS releases a hard FileLock if the holder dies."""
    global _file_lock
    if _file_lock is None:
        lock_dir = os.environ.get("REDFETCH_DATA_DIR") or user_data_dir("redfetch", "RedGuides")
        _file_lock = FileLock(os.path.join(lock_dir, "sync.lock"))
    return _file_lock


def vvmq_was_updated(execution_result: ExecutionResult, vvmq_id: str | None) -> bool:
    """True when this run actually wrote VVMQ (an already-current one is "skipped")."""
    if not vvmq_id:
        return False
    return any(
        item.resource_id == vvmq_id and item.outcome == "downloaded"
        for item in execution_result.items.values()
    )


def _vvmq_installed(vvmq_id: str, local_snapshot: LocalSnapshot) -> bool:
    """True when redfetch installed Very Vanilla MQ here. A build from elsewhere doesn't count."""
    vvmq_row = local_snapshot.install_targets.get(make_root_target_key(vvmq_id))
    return bool(vvmq_row and vvmq_row.version_local)  # a reset leaves 0 even if it was never installed


def vvmq_needs_level_2(execution_plan: ExecutionPlan, local_snapshot: LocalSnapshot) -> bool:
    """True when the Very Vanilla MQ that redfetch installed is held back for want of level 2."""
    vvmq_id = utils.get_current_vvmq_id()
    held_back = any(
        action.resource_id == vvmq_id and action.action == "block" and action.reason == "needs_level_2"
        for action in execution_plan.actions.values()
    )
    return held_back and _vvmq_installed(vvmq_id, local_snapshot)


def _level_2_line(resource_ids: set[str], local_snapshot: LocalSnapshot) -> str:
    """One line for everything a full run skipped for want of level 2."""
    count = len(resource_ids)
    vvmq_id = utils.get_current_vvmq_id()
    if vvmq_id not in resource_ids:
        return "1 resource needs level 2." if count == 1 else f"{count} resources need level 2."
    if _vvmq_installed(vvmq_id, local_snapshot):
        others = {1: "", 2: " and 1 other"}.get(count, f" and {count - 1} others")
        return f"Very Vanilla MQ{others} won't update without level 2."
    if count == 1:
        return "Very Vanilla MQ needs level 2."
    return f"{count} resources need level 2, including Very Vanilla MQ."


def _print_plan_summary(
    execution_plan: ExecutionPlan,
    local_snapshot: LocalSnapshot,
    resource_ids: list[str] | None = None,
) -> None:
    is_full_sync = resource_ids is None
    all_blocked = [
        action for action in execution_plan.actions.values()
        if action.action == "block"
    ]
    if is_full_sync:
        quiet = [a for a in all_blocked if PLAN_REASON_META[a.reason].quiet]
        blocked = [a for a in all_blocked if not PLAN_REASON_META[a.reason].quiet]
    else:
        quiet = []
        blocked = all_blocked

    counts = execution_plan.action_counts()
    print(f"Resources in scope: >>> {len(execution_plan.actions)} <<<")
    print(f"Resources to download: >>> {counts.get('download', 0)} <<<")
    if blocked:
        print(f"Resources blocked: >>> {len(blocked)} <<<")
        for action in blocked:
            label = action.title or action.resource_id
            print(f"  - {label} (id={action.resource_id}): {reason_message(action.reason)}")

    need_level_2 = {a.resource_id for a in quiet if a.reason == "needs_level_2"}
    if need_level_2:
        print(_level_2_line(need_level_2, local_snapshot))
    for reason, count in Counter(a.reason for a in quiet).items():
        if label := PLAN_REASON_META[reason].summary_label:
            print(f"{label}: >>> {count} <<<")

    if counts.get("untrack", 0):
        print(f"Resources to untrack: >>> {counts.get('untrack', 0)} <<<")


def _print_failure_detail(
    execution_plan: ExecutionPlan,
    resource_ids: list[str],
) -> None:
    """Print a hint when a targeted sync fails with zero scoped actions (resource not in scope at all)."""
    requested = {str(rid) for rid in resource_ids}
    has_scoped_actions = any(
        action.root_resource_id in requested
        for action in execution_plan.actions.values()
    )
    if not has_scoped_actions:
        print(
            f"No valid resources found for IDs: {resource_ids}. "
            "Are you on the right client? Did you opt_in in your settings.local.toml?"
        )


def _run_succeeded(
    *,
    execution_plan: ExecutionPlan,
    execution_result: ExecutionResult,
    resource_ids: list[str] | None,
) -> bool:
    """Targeted sync succeeds when there are no errors, at least one explicit root exists, and no target in the requested closure is blocked."""
    if execution_result.has_errors():
        return False

    if resource_ids is None:
        return True

    requested_root_ids = {str(resource_id) for resource_id in resource_ids}
    scoped_actions = [
        action
        for action in execution_plan.actions.values()
        if action.root_resource_id in requested_root_ids
    ]
    if not scoped_actions:
        return False

    if not any(action.explicit_root for action in scoped_actions):
        return False

    for action in scoped_actions:
        item = execution_result.items.get(action.target_key)
        if item is None or item.outcome == "blocked":
            return False
    return True


async def prepare_sync(
    db_path: str,
    headers: dict,
    resource_ids: list[str] | None = None,
) -> PreparedSync:
    """Run discovery -> remote snapshot -> planning, returning the plan without executing it."""
    settings_env = config.settings.ENV
    server_slug = servers.active_server_slug(settings_env)
    local_snapshot = await store.load_local_snapshot(db_path, server_slug)

    async with httpx.AsyncClient(
        headers=headers,
        http2=True,
        timeout=30.0,
        limits=httpx.Limits(max_connections=10, max_keepalive_connections=5),
    ) as client:
        manifest = await net.fetch_manifest_cached(client)
        sync_info = await api.fetch_sync_info(client)

    desired_set = sync_discovery.discover_desired_set(
        resource_ids=resource_ids,
        sync_info=sync_info,
        manifest=manifest,
        settings_env=settings_env,
    )
    remote_snapshot = sync_remote.fetch_remote_snapshot(
        desired_set=desired_set,
        manifest=manifest,
        sync_info=sync_info,
    )

    execution_plan = sync_planner.build_execution_plan(
        desired_set=desired_set,
        remote_snapshot=remote_snapshot,
        local_snapshot=local_snapshot,
        settings_env=settings_env,
    )

    return PreparedSync(
        desired_set=desired_set,
        remote_snapshot=remote_snapshot,
        local_snapshot=local_snapshot,
        execution_plan=execution_plan,
        sync_info=sync_info,
        server_slug=server_slug,
    )


async def sync(
    db_path: str,
    headers: dict,
    resource_ids: list[str] | None = None,
    on_event: SyncEventCallback | None = None,
) -> SyncOutcome:
    """Discover, plan, and execute a sync run against the API."""
    prepared = await prepare_sync(db_path, headers, resource_ids=resource_ids)
    desired_set = prepared.desired_set
    remote_snapshot = prepared.remote_snapshot
    local_snapshot = prepared.local_snapshot
    execution_plan = prepared.execution_plan

    _print_plan_summary(execution_plan, local_snapshot, resource_ids=resource_ids)

    if on_event:
        on_event(("total", execution_plan.action_counts()["download"], None))

    execution_result = await sync_executor.execute_plan(
        headers=headers,
        desired_set=desired_set,
        remote_snapshot=remote_snapshot,
        execution_plan=execution_plan,
        on_event=on_event,
        on_download_success=lambda target, action, remote: store.record_download_success(
            db_path,
            target=target,
            action=action,
            remote_state=remote,
            server_slug=prepared.server_slug,
        ),
    )

    try:
        await store.record_installed_state(
            db_path,
            desired_set=desired_set,
            remote_snapshot=remote_snapshot,
            local_snapshot=local_snapshot,
            execution_plan=execution_plan,
            execution_result=execution_result,
            server_slug=prepared.server_slug,
        )
    except Exception as exc:
        print(f"Warning: failed to record sync state: {exc}")

    success = _run_succeeded(
        execution_plan=execution_plan,
        execution_result=execution_result,
        resource_ids=resource_ids,
    )
    vvmq_updated = vvmq_was_updated(
        execution_result, utils.get_current_vvmq_id(config.settings.ENV)
    )

    if execution_result.lost_connection:
        done = sum(item.outcome == "downloaded" for item in execution_result.items.values())
        total = execution_plan.action_counts()["download"]
        print(f"Lost connection to RedGuides. {done} of {total} updated. Try again when you're back online.")
    elif execution_result.has_errors():
        errored_items = [
            item
            for item in execution_result.items.values()
            if item.outcome == "error"
        ]
        if errored_items:
            print("One or more resources failed to download.")
            for item in errored_items:
                detail = f": {item.error_detail}" if item.error_detail else ""
                print(f"  - {item.resource_id}{detail}")
    elif resource_ids is not None and not success:
        _print_failure_detail(execution_plan, resource_ids)
    elif any(item.outcome == "downloaded" for item in execution_result.items.values()):
        print("All resources downloaded successfully.")
    elif execution_plan.nothing_installed():
        print(NOTHING_TO_UPDATE)
    else:
        print("All resources are up-to-date; no downloads were necessary.")

    return SyncOutcome(
        success=success,
        vvmq_updated=vvmq_updated,
        vvmq_needs_level_2=vvmq_needs_level_2(execution_plan, local_snapshot),
        status="no_connection" if execution_result.lost_connection else None,
        execution_plan=execution_plan,
        execution_result=execution_result,
    )


def force_easyfind_emu_mode() -> None:
    """MQ2EasyFind can't zone on RoF2 servers unless it ignores its zone connection data."""
    try:
        if config.settings.ENV not in config.MULTI_SERVER_ENVS:
            return  # live and test need that data
        mq_folder = utils.get_vvmq_path()
        if not mq_folder or not os.path.isdir(os.path.join(mq_folder, "config")):
            return  # no MQ folder yet
        path = os.path.join(mq_folder, "config", "EasyFind.yaml")
        settings = {}
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                loaded = yaml.safe_load(f)
            settings = loaded if isinstance(loaded, dict) else {}
        if settings.get("IgnoreZoneConnectionData") is True:
            return
        settings["IgnoreZoneConnectionData"] = True
        config.atomic_write_text(path, yaml.safe_dump(settings, sort_keys=False))
        print("EasyFind: set IgnoreZoneConnectionData to true for RoF2 servers.")
    except Exception as exc:
        print(f"EasyFind config warning: {exc}")  # never fails the sync


async def run_sync(
    db_path: str,
    headers: dict,
    resource_ids: list[str] | None = None,
    on_event: SyncEventCallback | None = None,
) -> SyncOutcome:
    """Top-level entry point: run the sync pipeline under a global lock, then navmesh if applicable."""
    global _sync_lock
    if _sync_lock is None:
        _sync_lock = asyncio.Lock()

    try:
        async with _sync_lock:
            process_lock = _process_lock()
            try:
                held = process_lock.acquire(blocking=False)
            except Timeout:
                print("Another redfetch process is already updating; skipping this run.")
                return SyncOutcome(success=False, status="busy")
            with held:
                result = await sync(
                    db_path,
                    headers,
                    resource_ids=resource_ids,
                    on_event=on_event,
                )

                if resource_ids is None:
                    from redfetch import navmesh

                    if result.status != "no_connection":
                        try:
                            await navmesh.sync_navmeshes(
                                db_path,
                                on_event=on_event,
                            )
                        except Exception as exc:
                            # A navmesh failure must never fail the full sync
                            print(f"navmesh sync warning: {exc}")

                    force_easyfind_emu_mode()

                return result
    except (KeyboardInterrupt, asyncio.CancelledError):
        print("Download canceled by user.")
        return SyncOutcome(success=False, status="cancelled")
