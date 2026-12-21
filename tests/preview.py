"""The real redfetch TUI on your own settings, with the account, the update check and every
download faked. Nothing leaves this computer.

    hatch run dev:preview                # level 2, ~1.5s per download
    hatch run dev:preview-level1         # level 1; Ding makes you level 2
    hatch run dev:preview 0.5            # faster
    hatch run dev:preview fail           # the second download fails
    hatch run dev:preview unverified     # the level can't be checked
    hatch run dev:preview firstrun       # first-run setup into a new temp folder, then the TUI

Only what the TUI asks of the network is faked, so everything else is what's in the repo.
test_tui_app.py runs the app on these fakes, so a change that breaks them fails the suite.
"""
import asyncio
import os
import sys
import tempfile
from types import SimpleNamespace

import httpx

from redfetch import api, auth, config, config_firstrun, desktop_shortcut, net, post_update, store, sync, tui
from redfetch.sync_types import ExecutionPlan, PlannedAction, SyncInfo, SyncOutcome

NAME = "Redbot"
NAVMESHES = 8
FAILS = "2"  # with fail, this download errors
LEVEL_2_ONLY = {"Very Vanilla MQ"}
WAITING = [
    ("Very Vanilla MQ", "outdated"),
    ("KissAssist", "outdated"),
    ("Lazarus Lua", "not_installed"),
    ("MySEQ", "install_context_changed"),
    ("EQ Maps (Brewall)", "outdated"),
    ("MuleAssist", "outdated"),
    ("RGMercs Lua", "outdated"),
    ("Buttonmaster", "not_installed"),
    ("LootNScoot", "outdated"),
    ("Alphabetical Hunter", "outdated"),
    ("BuffBot", "not_installed"),
    ("Tribute Manager", "outdated"),
    ("Grind Lua", "outdated"),
    ("Bard Twist Helper", "install_context_changed"),
    ("Tradeskill Planner", "outdated"),
    ("Spell Set Swapper", "outdated"),
    ("Corpse Runner", "not_installed"),
    ("Group Health HUD", "outdated"),
    ("Merc Commander", "outdated"),
    ("Zone Notes", "outdated"),
]
TITLES = {str(n): title for n, (title, _) in enumerate(WAITING, start=1)}


def fakes(level_2: bool | None = True, step: float = 1.5, fail: bool = False) -> dict:
    """Stand-ins by (module, name). level_2 None is an account whose level can't be checked."""
    fetched = set()

    def plan() -> ExecutionPlan:
        actions = {}
        for n, (title, reason) in enumerate(WAITING, start=1):
            rid = str(n)
            action = "download"
            if rid in fetched:
                action, reason = "skip", "already_current"
            elif title in LEVEL_2_ONLY and not level_2:
                action, reason = "block", "needs_level_2"
            actions[f"/{rid}/"] = PlannedAction(
                target_key=f"/{rid}/", resource_id=rid, root_resource_id=rid,
                target_kind="root", action=action, reason=reason, title=title,
            )
        return ExecutionPlan(actions=actions)

    async def prepare_sync(*_, **__):
        await asyncio.sleep(step / 3)
        if level_2 is None:
            raise httpx.ConnectError("offline")
        return SimpleNamespace(sync_info=SyncInfo(is_level_2=level_2), execution_plan=plan())

    async def run_sync(*_, resource_ids=None, on_event=None, **__):
        emit = on_event or (lambda event: None)
        current = plan()
        if resource_ids:
            picked = [(rid, TITLES.get(rid, f"Resource {rid}")) for rid in resource_ids]
        else:
            picked = [(a.resource_id, a.title) for a in current.actions.values() if a.action == "download"]
        emit(("total", len(picked), None))
        failed = False
        for rid, title in picked:
            emit(("start", rid, title))
            print(f"Downloading {title}...")
            await asyncio.sleep(step)
            if fail and rid == FAILS:
                failed = True
                emit(("done", rid, "error"))
            else:
                fetched.add(rid)
                emit(("done", rid, "downloaded"))
        if not resource_ids:
            emit(("add_total", NAVMESHES, None))
            for n in range(NAVMESHES):
                await asyncio.sleep(step / 3)
                emit(("done", f"nav{n}", "downloaded"))
        return SyncOutcome(success=not failed, execution_plan=current)

    async def get_sync_info(*_, **__):
        nonlocal level_2
        level_2 = True  # Ding always dings
        return SyncInfo(is_level_2=True)

    async def get_username(*_, **__):
        return NAME

    async def get_api_headers(*_, **__):
        return {}

    async def mq_is_up(*_, **__):
        return False

    async def no_offer(*_, **__):
        return post_update.PendingOffer(post_update.Decision.NONE, None, None)

    return {
        (auth, "get_username"): get_username,
        (auth, "get_api_headers"): get_api_headers,
        (api, "get_sync_info"): get_sync_info,
        (net, "is_mq_down"): mq_is_up,
        (sync, "prepare_sync"): prepare_sync,
        (sync, "run_sync"): run_sync,
        (store, "initialize_db"): lambda *_, **__: None,
        (store, "reset_download_dates_for_resources"): lambda *_, **__: True,
        (post_update, "prepare"): no_offer,
    }


def _swap(module, name, value) -> None:
    getattr(module, name)  # a rename fails here, rather than reaching the real thing
    setattr(module, name, value)


def _first_run_in(folder: str) -> None:
    """Make this PC look new to the setup, with everything it writes kept in folder."""
    os.environ["PUBLIC"] = folder
    _swap(config, "DEFAULT_CONFIG_DIR", os.path.join(folder, "config"))
    _swap(config_firstrun, "user_config_dir", lambda *_, **__: config.DEFAULT_CONFIG_DIR)
    _swap(desktop_shortcut, "create_shortcut", lambda *_, **__: "(skipped in the preview)")
    print(f"First run in {folder}")


def main(args: list[str]) -> None:
    step = next((float(a) for a in args if a.replace(".", "", 1).isdigit()), 1.5)
    level_2 = False if "level1" in args else None if "unverified" in args else True
    _swap(config, "write_breadcrumb", lambda: None)  # your installed redfetch stays the one on record
    if "firstrun" in args:
        _first_run_in(tempfile.mkdtemp(prefix="redfetch-preview-"))
    config.initialize_config()
    for (module, name), fake in fakes(level_2, step, "fail" in args).items():
        _swap(module, name, fake)
    tui.run_textual_ui()


if __name__ == "__main__":
    main(sys.argv[1:])
