"""The real redfetch TUI on a copy of your settings, with the account, the update check and every
download faked. Settings you change last until the preview closes, and nothing leaves this computer.

    hatch run dev:preview                # level 2, ~1.5s per download
    hatch run dev:preview-level1         # level 1; Ding makes you level 2
    hatch run dev:preview 0.5            # faster
    hatch run dev:preview --fail         # the second download fails
    hatch run dev:preview --unverified   # the level can't be checked
    hatch run dev:preview --firstrun     # first-run setup as on a new PC, then the TUI

Only what the TUI asks of the network is faked, so everything else is what's in the repo.
The TUI tests run the app on these fakes, so a change that breaks them fails the suite.
"""

import asyncio
import os
import shutil
import tempfile
from types import SimpleNamespace
from typing import Annotated
from unittest import mock

import httpx
import typer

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
                target_key=f"/{rid}/",
                resource_id=rid,
                root_resource_id=rid,
                target_kind="root",
                action=action,
                reason=reason,
                title=title,
            )
        return ExecutionPlan(actions=actions)

    async def prepare_sync(*_, **__):
        await asyncio.sleep(step / 3)
        if level_2 is None:
            raise httpx.ConnectError("offline")
        return SimpleNamespace(sync_info=SyncInfo(is_level_2=level_2), execution_plan=plan())

    async def run_sync(*_, on_event, resource_ids=None, **__):
        current = plan()
        if resource_ids:
            picked = [(rid, TITLES.get(rid, f"Resource {rid}")) for rid in resource_ids]
        else:
            picked = [(a.resource_id, a.title) for a in current.actions.values() if a.action == "download"]
        on_event(("total", len(picked), None))
        failed = False
        for rid, title in picked:
            on_event(("start", rid, title))
            print(f"Downloading {title}...")
            await asyncio.sleep(step)
            if fail and rid == FAILS:
                failed = True
                on_event(("done", rid, "error"))
            else:
                fetched.add(rid)
                on_event(("done", rid, "downloaded"))
        if not resource_ids:
            on_event(("add_total", NAVMESHES, None))
            for n in range(NAVMESHES):
                await asyncio.sleep(step / 3)
                on_event(("done", f"nav{n}", "downloaded"))
        # Very Vanilla MQ is waiting as "outdated", so a level 1 member here once had level 2.
        lapsed = not level_2 and not resource_ids
        return SyncOutcome(success=not failed, execution_plan=current, vvmq_needs_level_2=lapsed)

    async def get_sync_info(*_, **__):
        nonlocal level_2
        level_2 = True  # Ding always dings
        return SyncInfo(is_level_2=True)

    no_offer = post_update.PendingOffer(post_update.Decision.NONE, None, None)
    return {
        (auth, "get_username"): mock.AsyncMock(return_value=NAME),
        (auth, "get_api_headers"): mock.AsyncMock(return_value={}),
        (api, "get_sync_info"): get_sync_info,
        (net, "is_mq_down"): mock.AsyncMock(return_value=False),
        (sync, "prepare_sync"): prepare_sync,
        (sync, "run_sync"): run_sync,
        (store, "initialize_db"): lambda *_, **__: None,
        (store, "reset_download_dates_for_resources"): lambda *_, **__: True,
        (post_update, "prepare"): mock.AsyncMock(return_value=no_offer),
    }


def _swap(module, name, value) -> None:
    mock.patch.object(module, name, value).start()  # a rename fails here, rather than reaching the real thing


def _os_config_in(folder: str) -> None:
    """Make folder the OS config folder, where redfetch finds which settings folder is yours."""
    _swap(config, "DEFAULT_CONFIG_DIR", folder)
    _swap(config_firstrun, "user_config_dir", lambda *_, **__: folder)


def _first_run_in(folder: str) -> None:
    """Make this PC look new to the setup, with everything it writes kept in folder."""
    os.environ["PUBLIC"] = folder
    _os_config_in(os.path.join(folder, "config"))
    _swap(desktop_shortcut, "create_shortcut", lambda *_, **__: "(skipped in the preview)")
    print(f"First run in {folder}")


def _copy_of_yours_in(folder: str) -> None:
    """Copy your settings folder into folder and run on that, leaving out the folders in it (your
    downloads are usually one) but .cache, which says what's installed. Downloads still default
    to your folder, which the fake downloads never write to."""
    with open(os.path.join(config.DEFAULT_CONFIG_DIR, "first_run_complete"), encoding="utf-8", errors="replace") as f:
        yours = f.read().strip()
    data_dir = config.data_dir_for(yours)

    def folders_but_cache(path, names):
        return [n for n in names if path == yours and n != ".cache" and os.path.isdir(os.path.join(path, n))]

    shutil.copytree(yours, folder, ignore=folders_but_cache, dirs_exist_ok=True)
    _os_config_in(folder)
    config_firstrun.create_first_run_flag(folder, folder)
    _swap(config, "data_dir_for", lambda _: data_dir)


def main(
    step: Annotated[float, typer.Argument(help="Seconds a download takes.")] = 1.5,
    level1: Annotated[bool, typer.Option("--level1", help="A level 1 account. Ding makes it level 2.")] = False,
    unverified: Annotated[bool, typer.Option("--unverified", help="The level can't be checked.")] = False,
    fail: Annotated[bool, typer.Option("--fail", help="The second download fails.")] = False,
    firstrun: Annotated[bool, typer.Option("--firstrun", help="First-run setup as on a new PC, then the TUI.")] = False,
) -> None:
    level_2 = False if level1 else None if unverified else True
    # Deleted when the preview closes, so nothing you change outlives it
    with tempfile.TemporaryDirectory(prefix="redfetch-preview-", ignore_cleanup_errors=True) as folder:
        if firstrun or not config_firstrun.is_configured():
            _first_run_in(folder)
        else:
            _copy_of_yours_in(folder)
        config.initialize_config()
        for (module, name), fake in fakes(level_2, step, fail).items():
            _swap(module, name, fake)
        tui.run_textual_ui()


if __name__ == "__main__":
    typer.run(main)
