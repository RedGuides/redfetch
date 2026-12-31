"""Planner-level tests for execution eligibility and blocking."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from conftest import _eq_folder, _install_macroquest, _install_settings, _plan_with
from redfetch import sync
from redfetch.sync_discovery import discover_desired_set
from redfetch.sync_planner import build_execution_plan
from redfetch.sync_remote import fetch_remote_snapshot
from redfetch.sync_types import (
    DesiredInstallTarget,
    DesiredSet,
    ExecutionResult,
    ExecutionResultItem,
    LocalInstallState,
    LocalSnapshot,
    PreparedSync,
    RemoteArtifact,
    RemoteResourceState,
    RemoteSnapshot,
    SyncInfo,
)

pytestmark = pytest.mark.usefixtures("live_settings")

_EMPTY_MANIFEST = {"resources": {}}


def root_target(resource_id: str, *, title: str = "Resource", category_id: int = 8) -> DesiredInstallTarget:
    return DesiredInstallTarget(
        target_key=f"/{resource_id}/",
        resource_id=resource_id,
        parent_id=None,
        parent_target_key=None,
        root_resource_id=resource_id,
        target_kind="root",
        sources={"special"},
        title=title,
        category_id=category_id,
        resolved_path=f"C:/downloads/{resource_id}",
        subfolder=None,
        flatten=False,
        protected_files=[],
        explicit_root=False,
    )


def dependency_target(resource_id: str, parent_id: str) -> DesiredInstallTarget:
    return DesiredInstallTarget(
        target_key=f"/{parent_id}/{resource_id}/",
        resource_id=resource_id,
        parent_id=parent_id,
        parent_target_key=f"/{parent_id}/",
        root_resource_id=parent_id,
        target_kind="dependency",
        sources={"dependency"},
        title=f"Dependency {resource_id}",
        category_id=8,
        resolved_path=f"C:/downloads/{parent_id}/{resource_id}",
        subfolder=None,
        flatten=False,
        protected_files=[],
        explicit_root=False,
    )


def desired_set_with_targets(*targets: DesiredInstallTarget) -> DesiredSet:
    return DesiredSet(
        mode="full",
        resource_ids={target.resource_id for target in targets},
        install_targets={target.target_key: target for target in targets},
    )


def downloadable_remote(resource_id: str, *, version_id: int = 101, title: str = "Resource") -> RemoteResourceState:
    return RemoteResourceState(
        resource_id=resource_id,
        title=title,
        category_id=8,
        version_id=version_id,
        status="downloadable",
        artifact=RemoteArtifact(
            filename=f"{resource_id}.zip",
            download_url=f"https://example.com/{resource_id}.zip",
            file_hash="d41d8cd98f00b204e9800998ecf8427e",
        ),
    )


def blocked_remote(resource_id: str, status: str) -> RemoteResourceState:
    return RemoteResourceState(
        resource_id=resource_id,
        title=f"Blocked {resource_id}",
        category_id=8,
        version_id=101,
        status=status,
        artifact=None,
    )


def local_state(resource_id: str, *, version_local: int | None, parent_id: str | None = None) -> LocalInstallState:
    target_key = f"/{resource_id}/" if parent_id is None else f"/{parent_id}/{resource_id}/"
    return LocalInstallState(
        target_key=target_key,
        resource_id=resource_id,
        parent_id=parent_id,
        parent_target_key=None if parent_id is None else f"/{parent_id}/",
        root_resource_id=resource_id if parent_id is None else parent_id,
        target_kind="root" if parent_id is None else "dependency",
        title=f"Local {resource_id}",
        category_id=8,
        version_local=version_local,
        version_remote=version_local,
        resolved_path=f"C:/downloads/{resource_id}",
        subfolder=None,
        flatten=False,
        protected_files=[],
        is_special=parent_id is None,
        is_watching=False,
        is_licensed=False,
        is_explicit=False,
        is_dependency=parent_id is not None,
    )


def test_plan_allows_downloadable_special_resource():
    target = root_target("151", title="Downloadable Special")
    execution_plan = build_execution_plan(
        desired_set=desired_set_with_targets(target),
        remote_snapshot=RemoteSnapshot(
            resources={"151": downloadable_remote("151", version_id=2001, title="Downloadable Special")}
        ),
        local_snapshot=LocalSnapshot(),
        settings_env="LIVE",
    )

    action = execution_plan.actions["/151/"]
    assert action.action == "download"
    assert action.reason == "not_installed"


def test_plan_blocks_special_resource_when_user_lacks_access():
    target = root_target("151", title="Blocked Special")
    execution_plan = build_execution_plan(
        desired_set=desired_set_with_targets(target),
        remote_snapshot=RemoteSnapshot(resources={"151": blocked_remote("151", "access_denied")}),
        local_snapshot=LocalSnapshot(),
        settings_env="LIVE",
    )

    action = execution_plan.actions["/151/"]
    assert action.action == "block"
    assert action.reason == "access_denied"


async def test_sync_aborts_before_execution_when_discovery_fails(tmp_path):
    db_path = str(tmp_path / "queue_rules.db")
    with (
        patch("redfetch.sync.store.load_local_snapshot", new=AsyncMock(return_value=LocalSnapshot())),
        patch("redfetch.sync.net.fetch_manifest_cached", new=AsyncMock(return_value=_EMPTY_MANIFEST)),
        patch("redfetch.sync.api.fetch_sync_info", new=AsyncMock(return_value=SyncInfo())),
        patch(
            "redfetch.sync.sync_discovery.discover_desired_set",
            new=MagicMock(side_effect=RuntimeError("metadata exploded")),
        ),
        patch("redfetch.sync.sync_executor.execute_plan", new=AsyncMock()) as execute_mock,
    ):
        with pytest.raises(RuntimeError, match="metadata exploded"):
            await sync.sync(db_path, headers={}, resource_ids=None)

    assert execute_mock.await_count == 0


def test_plan_blocks_stale_special_row_without_fresh_metadata():
    target = root_target("151", title="Stale Special")
    local_snapshot = LocalSnapshot(
        install_targets={
            "/151/": local_state("151", version_local=77),
        }
    )
    execution_plan = build_execution_plan(
        desired_set=desired_set_with_targets(target),
        remote_snapshot=RemoteSnapshot(resources={"151": blocked_remote("151", "no_files")}),
        local_snapshot=local_snapshot,
        settings_env="LIVE",
    )

    action = execution_plan.actions["/151/"]
    assert action.action == "block"
    assert action.reason == "no_files"


def test_plan_blocks_dependency_when_parent_is_blocked():
    root = root_target("151", title="Blocked Parent")
    child = dependency_target("1865", "151")
    execution_plan = build_execution_plan(
        desired_set=desired_set_with_targets(root, child),
        remote_snapshot=RemoteSnapshot(
            resources={
                "151": blocked_remote("151", "access_denied"),
                "1865": downloadable_remote("1865", version_id=1234, title="Dependency Only"),
            }
        ),
        local_snapshot=LocalSnapshot(
            install_targets={
                "/151/": local_state("151", version_local=50),
            }
        ),
        settings_env="LIVE",
    )

    parent_action = execution_plan.actions["/151/"]
    child_action = execution_plan.actions["/151/1865/"]
    assert parent_action.action == "block"
    assert parent_action.reason == "access_denied"
    assert child_action.action == "block"
    assert child_action.reason == "parent_blocked"


async def test_targeted_sync_returns_false_when_dependency_in_requested_closure_is_blocked(tmp_path):
    db_path = str(tmp_path / "queue_rules.db")
    root = root_target("151", title="Requested Root")
    root.sources.add("explicit")
    root.explicit_root = True
    child = dependency_target("1865", "151")

    desired_set = desired_set_with_targets(root, child)
    desired_set.mode = "targeted"
    desired_set.requested_root_ids = {"151"}

    remote_snapshot = RemoteSnapshot(
        resources={
            "151": downloadable_remote("151", version_id=2001, title="Requested Root"),
            "1865": blocked_remote("1865", "access_denied"),
        }
    )
    execution_result = ExecutionResult(
        items={
            "/151/": ExecutionResultItem(
                target_key="/151/",
                resource_id="151",
                outcome="downloaded",
                reason="not_installed",
                written_version=2001,
            ),
            "/151/1865/": ExecutionResultItem(
                target_key="/151/1865/",
                resource_id="1865",
                outcome="blocked",
                reason="access_denied",
                written_version=None,
            ),
        }
    )

    with (
        patch("redfetch.sync.store.load_local_snapshot", new=AsyncMock(return_value=LocalSnapshot())),
        patch("redfetch.sync.net.fetch_manifest_cached", new=AsyncMock(return_value=_EMPTY_MANIFEST)),
        patch("redfetch.sync.api.fetch_sync_info", new=AsyncMock(return_value=SyncInfo())),
        patch("redfetch.sync.sync_discovery.discover_desired_set", new=MagicMock(return_value=desired_set)),
        patch("redfetch.sync.sync_remote.fetch_remote_snapshot", new=MagicMock(return_value=remote_snapshot)),
        patch("redfetch.sync.sync_executor.execute_plan", new=AsyncMock(return_value=execution_result)),
        patch("redfetch.sync.store.record_installed_state", new=AsyncMock()),
    ):
        ok = await sync.sync(db_path, headers={}, resource_ids=["151"])

    assert ok.success is False


async def test_targeted_sync_returns_true_when_requested_closure_only_untracks_stale_dependency(tmp_path):
    db_path = str(tmp_path / "queue_rules.db")
    root = root_target("151", title="Requested Root")
    root.sources.add("explicit")
    root.explicit_root = True

    desired_set = desired_set_with_targets(root)
    desired_set.mode = "targeted"
    desired_set.requested_root_ids = {"151"}

    local_snapshot = LocalSnapshot(
        install_targets={
            "/151/": local_state("151", version_local=50),
            "/151/1865/": local_state("1865", version_local=50, parent_id="151"),
        }
    )
    remote_snapshot = RemoteSnapshot(
        resources={
            "151": downloadable_remote("151", version_id=2001, title="Requested Root"),
        }
    )
    execution_result = ExecutionResult(
        items={
            "/151/": ExecutionResultItem(
                target_key="/151/",
                resource_id="151",
                outcome="downloaded",
                reason="outdated",
                written_version=2001,
            ),
            "/151/1865/": ExecutionResultItem(
                target_key="/151/1865/",
                resource_id="1865",
                outcome="untracked",
                reason="not_desired",
                written_version=None,
            ),
        }
    )

    with (
        patch("redfetch.sync.store.load_local_snapshot", new=AsyncMock(return_value=local_snapshot)),
        patch("redfetch.sync.net.fetch_manifest_cached", new=AsyncMock(return_value=_EMPTY_MANIFEST)),
        patch("redfetch.sync.api.fetch_sync_info", new=AsyncMock(return_value=SyncInfo())),
        patch("redfetch.sync.sync_discovery.discover_desired_set", new=MagicMock(return_value=desired_set)),
        patch("redfetch.sync.sync_remote.fetch_remote_snapshot", new=MagicMock(return_value=remote_snapshot)),
        patch("redfetch.sync.sync_executor.execute_plan", new=AsyncMock(return_value=execution_result)),
        patch("redfetch.sync.store.record_installed_state", new=AsyncMock()),
    ):
        ok = await sync.sync(db_path, headers={}, resource_ids=["151"])

    assert ok.success is True


# --- without MacroQuest --------------------------------------------------------

# LUA sorts before VVMQ, so these tests notice if VVMQ stops being planned first.
VVMQ, LUA, MEMBER_LUA, MAPS = "1974", "1000", "5001", "153"
OPTED_OUT = f"[LIVE.SPECIAL_RESOURCES.{VVMQ}]\nopt_in = false\n"


def _entry(title, category_id, access_tier=None):
    return {
        "title": title,
        "version_id": 7,
        "parent_category_id": category_id,
        "access_tier": access_tier,
        "current_files": [{"filename": "file.zip", "download_url": "https://example.com/file.zip"}],
    }


MANIFEST = {
    "resources": {
        VVMQ: _entry("Very Vanilla MQ", 11, "level2"),
        LUA: _entry("Public Lua", 25),
        MEMBER_LUA: _entry("Level 2 Lua", 25, "level2"),
        MAPS: _entry("Brewall's Maps", 8),
    }
}


def _plan(*, level=1, resource_ids=None, local=None):
    """Plans a run for someone who watches both luas."""
    info = SyncInfo(is_level_2=level == 2, watched={LUA, MEMBER_LUA})
    desired = discover_desired_set(
        resource_ids=resource_ids,
        sync_info=info,
        manifest=MANIFEST,
        settings_env="LIVE",
    )
    return build_execution_plan(
        desired_set=desired,
        remote_snapshot=fetch_remote_snapshot(desired_set=desired, manifest=MANIFEST, sync_info=info),
        local_snapshot=local or LocalSnapshot(),
        settings_env="LIVE",
    )


def _decision(plan, resource_id):
    action = plan.actions[f"/{resource_id}/"]
    return action.action, action.reason


def _installed(resource_id, version=7):
    """A local row from an earlier run that installed the resource in the MQ folder."""
    return LocalSnapshot(install_targets={f"/{resource_id}/": local_state(resource_id, version_local=version)})


WAITS, INSTALLS = ("block", "no_macroquest"), ("download", "not_installed")


@pytest.mark.parametrize(
    "level, has_exe, local_toml, expected",
    [
        (1, False, "", WAITS),
        (1, True, "", INSTALLS),
        (2, False, "", INSTALLS),  # a first run: this one downloads Very Vanilla MQ
        (2, False, OPTED_OUT, WAITS),
        (2, True, OPTED_OUT, INSTALLS),
    ],
)
def test_a_public_lua_needs_macroquest(tmp_path, monkeypatch, level, has_exe, local_toml, expected):
    _install_settings(tmp_path, monkeypatch, local_toml, env="LIVE")
    if has_exe:
        _install_macroquest(tmp_path)

    assert _decision(_plan(level=level), LUA) == expected


def test_a_single_download_needs_macroquest_too(capsys):
    plan = _plan(level=2, resource_ids=[LUA])
    sync._print_plan_summary(plan, LocalSnapshot(), [LUA])

    assert _decision(plan, LUA) == WAITS
    assert "MacroQuest isn't installed" in capsys.readouterr().out
    assert _decision(_plan(level=2, resource_ids=[VVMQ]), VVMQ) == INSTALLS


def test_only_the_mq_folder_waits_for_macroquest(tmp_path, monkeypatch):
    local_toml = f"""
[LIVE]
EQPATH = '{_eq_folder(tmp_path)}'
[LIVE.CATEGORY_PATHS]
lua = 'scripts'
[LIVE.SPECIAL_RESOURCES.{MAPS}]
opt_in = true
"""
    _install_settings(tmp_path, monkeypatch, local_toml, env="LIVE")

    plan = _plan()

    assert _decision(plan, LUA) == INSTALLS
    assert _decision(plan, MAPS) == INSTALLS


@pytest.mark.parametrize("has_exe, expected", [(True, ("skip", "already_current")), (False, INSTALLS)])
def test_a_missing_macroquest_is_reinstalled(tmp_path, has_exe, expected):
    """Antivirus can take MacroQuest.exe while redfetch's record still says current."""
    if has_exe:
        _install_macroquest(tmp_path)
    local = _installed(VVMQ)
    row = local.install_targets[f"/{VVMQ}/"]
    row.resolved_path = str(tmp_path / "Downloads" / "VanillaMQ_LIVE")
    row.protected_files = ["CharSelect.cfg", "Zoned.cfg", "MQ2Map.ini", "MQ2MoveUtils.ini"]

    plan = _plan(level=2, local=local)

    assert _decision(plan, VVMQ) == expected
    assert _decision(plan, LUA) == INSTALLS


# --- the plan summary ------------------------------------------------------------


def _summary(capsys, local=None, resource_ids=None):
    sync._print_plan_summary(_plan(local=local, resource_ids=resource_ids), local or LocalSnapshot(), resource_ids)
    return capsys.readouterr().out


def test_a_full_run_folds_what_level_1_cant_have(capsys):
    out = _summary(capsys)

    assert "2 resources need level 2, including Very Vanilla MQ." in out
    assert "Skipped until MacroQuest.exe is in your MQ folder: >>> 1 <<<" in out
    for title in ("Level 2 Lua", "Public Lua"):
        assert title not in out


def test_a_single_download_prints_the_level_2_reason(capsys):
    out = _summary(capsys, resource_ids=[MEMBER_LUA])

    assert "Level 2 Lua (id=5001): Requires Level 2 membership" in out
    assert "need level 2" not in out


@pytest.mark.parametrize(
    "local, expected",
    [
        (_installed(VVMQ), "Very Vanilla MQ and 1 other won't update without level 2."),
        # --force and reset zero every row, even one that was only ever blocked
        (_installed(VVMQ, version=0), "2 resources need level 2, including Very Vanilla MQ."),
        (_installed(VVMQ, version=None), "2 resources need level 2, including Very Vanilla MQ."),
    ],
)
def test_a_lapsed_level_2_is_told_very_vanilla_wont_update(capsys, local, expected):
    assert expected in _summary(capsys, local)


@pytest.mark.parametrize(
    "ids, lapsed, expected",
    [
        ({"1"}, False, "1 resource needs level 2."),
        ({"1", "2"}, True, "2 resources need level 2."),  # opted out of Very Vanilla MQ
        ({VVMQ}, False, "Very Vanilla MQ needs level 2."),
        ({VVMQ}, True, "Very Vanilla MQ won't update without level 2."),
        ({VVMQ, "1", "2"}, True, "Very Vanilla MQ and 2 others won't update without level 2."),
    ],
)
def test_the_level_2_line_reads_right_at_any_count(ids, lapsed, expected):
    assert sync._level_2_line(ids, _installed(VVMQ) if lapsed else LocalSnapshot()) == expected


@pytest.mark.parametrize(
    "level, local, held_back",
    [
        (1, _installed(VVMQ), True),
        (1, _installed(VVMQ, version=0), False),  # never installed, so nothing of theirs is out of date
        (1, LocalSnapshot(), False),
        (2, _installed(VVMQ), False),
    ],
)
def test_only_a_lapsed_level_2_has_very_vanilla_held_back(level, local, held_back):
    """The TUI says so after an update, where it used to say everything had updated."""
    assert sync.vvmq_needs_level_2(_plan(level=level, local=local), local) is held_back


# --- nothing installed -----------------------------------------------------------

BLOCKED, SKIPPED = ("block", "needs_level_2"), ("skip", "already_current")


@pytest.mark.parametrize(
    "decisions, nothing",
    [
        ((BLOCKED, ("untrack", "not_desired")), True),
        ((BLOCKED, ("download", "outdated")), False),
    ],
)
def test_a_plan_without_a_download_or_a_skip_has_nothing_installed(decisions, nothing):
    assert _plan_with(*decisions).nothing_installed() is nothing


async def _sync(*decisions, executed=None, **kwargs):
    """Run a sync of a plan with these decisions, with nothing fetched and nothing recorded."""
    prepared = PreparedSync(
        DesiredSet(mode="full"),
        RemoteSnapshot(),
        LocalSnapshot(),
        _plan_with(*decisions),
        SyncInfo(),
    )
    with (
        patch("redfetch.sync.prepare_sync", new=AsyncMock(return_value=prepared)),
        patch("redfetch.sync.sync_executor.execute_plan", new=AsyncMock(return_value=executed or ExecutionResult())),
        patch("redfetch.sync.store.record_installed_state", new=AsyncMock()),
    ):
        return await sync.sync("db", headers={}, **kwargs)


@pytest.mark.parametrize(
    "decisions, last_line",
    [
        ((BLOCKED,), sync.NOTHING_TO_UPDATE),
        ((BLOCKED, SKIPPED), "All resources are up-to-date; no downloads were necessary."),
    ],
)
async def test_a_run_with_nothing_installed_says_what_to_do(capsys, decisions, last_line):
    """A level 1 member with no maps and nothing watched was told everything is up to date,
    when nothing of theirs was ever installed."""
    assert (await _sync(*decisions)).success
    assert capsys.readouterr().out.splitlines()[-1] == last_line


# --- progress events ---------------------------------------------------------------

DOWNLOAD = ("download", "outdated")


async def test_lost_connection_reports_how_far_it_got(capsys):
    outcomes = {"/1/": "downloaded", "/2/": "error", "/3/": "error"}
    executed = ExecutionResult(
        lost_connection=True,
        items={
            key: ExecutionResultItem(target_key=key, resource_id=key.strip("/"), outcome=outcome, reason="outdated")
            for key, outcome in outcomes.items()
        },
    )

    outcome = await _sync(DOWNLOAD, DOWNLOAD, DOWNLOAD, executed=executed)

    assert outcome.status == "no_connection"
    assert capsys.readouterr().out.splitlines()[-1] == (
        "Lost connection to RedGuides. 1 of 3 updated. Try again when you're back online."
    )


async def test_the_total_counts_what_will_download():
    """Skips and blocks are over at once. Counted in, they had the progress most of the
    way along before the first download began."""
    events = []
    await _sync(BLOCKED, SKIPPED, DOWNLOAD, on_event=events.append)

    assert events == [("total", 1, None)]


async def test_only_a_download_reports_when_its_done():
    plan = _plan_with(BLOCKED, SKIPPED, DOWNLOAD)  # with no file to fetch, the download fails
    events = []
    result = await sync.sync_executor.execute_plan(
        headers={},
        desired_set=DesiredSet(mode="full"),
        remote_snapshot=RemoteSnapshot(),
        execution_plan=plan,
        on_event=events.append,
    )

    assert events == [("done", "3", "error")]
    assert [item.outcome for item in result.items.values()] == ["blocked", "skipped", "error"]
