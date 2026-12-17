"""Tests for the staged-update post-update flow (decide -> restart/cold-start) and its pieces."""

import asyncio
import os
import sys
from types import SimpleNamespace

import pytest

from conftest import _install_settings
from redfetch import main, post_update, processes, shortcuts, sync
from redfetch.shortcuts import FilteredLaunch, LaunchCommand
from redfetch.sync_types import ExecutionResult, ExecutionResultItem, SyncOutcome

# for tests whose fake paths/case-folding only behave under ntpath (CI also runs on ubuntu)
windows_paths = pytest.mark.skipif(sys.platform != "win32", reason="Windows path semantics")


@pytest.fixture
def fake_windows(monkeypatch):
    """Force the Windows-only branch in processes helpers."""
    monkeypatch.setattr(processes, "IS_WINDOWS", True)
    return monkeypatch


# --- restart_macroquest: close the MQ folder (including EQBCS), relaunch ---------------------
# EverQuest is never in the MQ folder (the user closes it), so there is no unload here.

class _KillableProc:
    def __init__(self, pid, sink):
        self.pid = pid
        self._sink = sink

    def terminate(self):
        self._sink.append(self.pid)

    def wait(self, timeout=None):
        pass


@windows_paths
def test_restart_closes_folder_including_eqbcs(fake_windows):
    # EQBCS is now closed with the rest of the folder; the loadout restarts it if opted in.
    killed = []
    folder_procs = [(100, "C:\\VanillaMQ\\LV3XGukn.exe"), (101, "C:\\VanillaMQ\\EQBCS.exe")]
    fake_windows.setattr(
        processes, "are_executables_running_in_folder",
        lambda folder: [(pid, path) for pid, path in folder_procs if pid not in killed],
    )
    fake_windows.setattr(processes, "get_eqgame_process_pids", lambda: [])
    fake_windows.setattr(processes, "_post_wm_close", lambda pids: set())
    fake_windows.setattr(processes.psutil, "Process", lambda pid: _KillableProc(pid, killed))
    fake_windows.setattr(
        processes.psutil, "wait_procs", lambda procs, timeout=None: (list(procs), [])
    )
    fake_windows.setattr(processes, "_spawned_loader_processes", lambda folder: [])
    ran = []
    fake_windows.setattr(
        processes, "run_executable", lambda folder, exe, *a, **k: ran.append((folder, exe)) or True
    )

    processes.restart_macroquest("C:\\VanillaMQ")

    assert killed == [100, 101]
    assert ran == [("C:\\VanillaMQ", "MacroQuest.exe")]


@windows_paths
def test_restart_aborts_when_eq_running(fake_windows):
    # TOCTOU backstop: EQ reappeared after the caller's gate; never terminate under a live game.
    fake_windows.setattr(processes, "get_eqgame_process_pids", lambda: [200])
    killed = []
    fake_windows.setattr(processes.psutil, "Process", lambda pid: _KillableProc(pid, killed))
    fake_windows.setattr(
        processes, "are_executables_running_in_folder",
        lambda folder: [(100, "C:\\VanillaMQ\\LV3XGukn.exe")],
    )
    ran = []
    fake_windows.setattr(processes, "run_executable", lambda *a, **k: ran.append(a) or True)

    with pytest.raises(RuntimeError, match="EverQuest"):
        processes.restart_macroquest("C:\\VanillaMQ")

    assert killed == [] and ran == []


@windows_paths
def test_restart_ignores_surviving_eqbcs(fake_windows):
    # A hung or elevated EQBCS process must not abort the relaunch because it
    # cannot trip MQ's loader dialog.
    killed = []
    fake_windows.setattr(processes, "get_eqgame_process_pids", lambda: [])
    fake_windows.setattr(processes, "_post_wm_close", lambda pids: set())
    fake_windows.setattr(processes, "_RESTART_LEFTOVER_GRACE_SEC", 0)
    fake_windows.setattr(
        processes, "are_executables_running_in_folder",
        lambda folder: [(101, "C:\\VanillaMQ\\EQBCS.exe")],  # survives every scan
    )
    fake_windows.setattr(processes.psutil, "Process", lambda pid: _KillableProc(pid, killed))
    fake_windows.setattr(
        processes.psutil, "wait_procs", lambda procs, timeout=None: ([], list(procs))
    )
    fake_windows.setattr(processes, "_spawned_loader_processes", lambda folder: [])
    ran = []
    fake_windows.setattr(
        processes, "run_executable", lambda folder, exe, *a, **k: ran.append((folder, exe)) or True
    )

    processes.restart_macroquest("C:\\VanillaMQ")

    assert killed == [101]  # we still tried to close it
    assert ran == [("C:\\VanillaMQ", "MacroQuest.exe")]  # but it didn't block the relaunch


# --- CLI surface adapter -------------------------------------------------------------

@pytest.fixture
def cli_surface(monkeypatch):
    surface = main._CliPostUpdate()

    def set_answers(*answers):
        """Queue Prompt.ask answers; a queued exception class is raised (Ctrl-C etc.)."""
        queue = iter(answers)
        asks = []

        def _ask(*a, **k):
            asks.append(a)
            answer = next(queue)
            if isinstance(answer, type) and issubclass(answer, BaseException):
                raise answer
            return answer

        monkeypatch.setattr(main, "Prompt", type("P", (), {"ask": staticmethod(_ask)}))
        return asks

    return monkeypatch, surface, set_answers


def test_cli_wait_for_eq_close_polls_until_gone(cli_surface):
    monkeypatch, surface, set_answers = cli_surface
    # eqgame present on the first check, gone on the second (user closed it after the prompt).
    pids = iter([[200], []])
    monkeypatch.setattr(main.processes, "get_eqgame_process_pids", lambda: next(pids))
    asks = set_answers("")

    assert asyncio.run(surface.wait_for_eq_close()) is True
    assert len(asks) == 1


def test_cli_wait_for_eq_close_ctrl_c_aborts(cli_surface):
    monkeypatch, surface, set_answers = cli_surface
    monkeypatch.setattr(main.processes, "get_eqgame_process_pids", lambda: [200])
    set_answers(KeyboardInterrupt)

    assert asyncio.run(surface.wait_for_eq_close()) is False


@pytest.mark.parametrize("interrupt", [EOFError, KeyboardInterrupt])
def test_cli_confirm_restart_degrades_on_no_stdin(cli_surface, interrupt):
    # headless run (piped/closed stdin): a successful update must not abort the CLI
    monkeypatch, surface, set_answers = cli_surface
    set_answers(interrupt)
    assert asyncio.run(surface.confirm_restart()) is False


@pytest.mark.parametrize("interrupt", [EOFError, KeyboardInterrupt])
def test_cli_ask_cold_start_degrades_on_no_stdin(cli_surface, interrupt):
    monkeypatch, surface, set_answers = cli_surface
    set_answers(interrupt)
    assert asyncio.run(surface.ask_cold_start()) == "no"


# --- running_executable_paths (single scan, no DLL inspection) -------------------------

class _FakeIterProc:
    pid = 100

    def __init__(self, exe):
        self.info = {"exe": exe}


@windows_paths
def test_running_executable_paths_normalizes_and_dedupes(monkeypatch):
    procs = [
        _FakeIterProc("C:\\VanillaMQ\\EQBCS.exe"),
        _FakeIterProc("C:\\VanillaMQ\\eqbcs.exe"),  # same path, different case
        _FakeIterProc(None),  # no exe -> ignored
    ]
    monkeypatch.setattr(processes.psutil, "process_iter", lambda attrs: procs)

    paths = processes.running_executable_paths()
    assert os.path.normcase(os.path.normpath("C:\\VanillaMQ\\EQBCS.exe")) in paths
    assert len(paths) == 1  # case-insensitive dedupe, None skipped


# --- macroquest_session_running: as MacroQuest.exe itself, or under a random name ---

def _norm_set(*paths):
    return {os.path.normcase(os.path.normpath(p)) for p in paths}


def test_session_ignores_unrecorded_exe_in_folder(tmp_path, monkeypatch):
    # With no loader recorded (fresh install), a stray exe in the folder is NOT a session.
    monkeypatch.setattr(processes, "_spawned_loader_name", lambda folder: None)
    running = _norm_set(str(tmp_path / "LV3XGukn.exe"))
    assert processes.macroquest_session_running(str(tmp_path), running) is False


@windows_paths
def test_session_running_matches_spawned_copy_outside_folder(tmp_path, monkeypatch):
    # RunFromTemp: the copy lives outside the MQ folder; found via MacroQuest.ini's name.
    monkeypatch.setattr(processes, "_spawned_loader_name", lambda folder: "Ab12Cd34.exe")
    running = _norm_set(str(tmp_path / "elsewhere" / "Ab12Cd34.exe"))
    assert processes.macroquest_session_running(str(tmp_path), running) is True


@windows_paths
def test_session_ignores_renamed_eqbcs_copy_when_loader_not_running(tmp_path, monkeypatch):
    # The reported bug: EQBCS runs as a random-named RunFromTemp copy next to MQ and survives it.
    monkeypatch.setattr(processes, "_spawned_loader_name", lambda folder: "LV3XGukn.exe")
    running = _norm_set(str(tmp_path / "wUUayFYjXM.exe"))  # an EQBCS copy; loader not running
    assert processes.macroquest_session_running(str(tmp_path), running) is False


@windows_paths
def test_session_matches_recorded_loader_amid_other_folder_exes(tmp_path, monkeypatch):
    # The recorded loader name is authoritative: MQ is up when that copy runs, whatever else
    # (LootSort, MeshGenerator, an EQBCS copy...) happens to share the folder.
    monkeypatch.setattr(processes, "_spawned_loader_name", lambda folder: "LV3XGukn.exe")
    running = _norm_set(str(tmp_path / "LV3XGukn.exe"), str(tmp_path / "LootSort.exe"))
    assert processes.macroquest_session_running(str(tmp_path), running) is True


@windows_paths
def test_session_detects_macroquest_exe_direct(tmp_path, monkeypatch):
    # RunFromTemp off: MacroQuest.exe runs directly from the folder -> unambiguously a session.
    monkeypatch.setattr(processes, "_spawned_loader_name", lambda folder: None)
    running = _norm_set(str(tmp_path / "MacroQuest.exe"))
    assert processes.macroquest_session_running(str(tmp_path), running) is True


def test_spawned_loader_name_parsed_from_ini(tmp_path):
    (tmp_path / "MacroQuest.ini").write_text(
        "[Other]\nSpawnedProcess=wrong.exe\n[Internal]\nSpawnedProcess=Ab12Cd34.exe\n"
    )
    assert processes._spawned_loader_name(str(tmp_path)) == "Ab12Cd34.exe"
    assert processes._spawned_loader_name(str(tmp_path / "missing")) is None


def test_spawned_loader_name_prefers_config_subfolder(tmp_path):
    # Current MQ writes its INI under config/; the reader must look there, and it wins over root.
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "MacroQuest.ini").write_text("[Internal]\nSpawnedProcess=fromconfig.exe\n")
    (tmp_path / "MacroQuest.ini").write_text("[Internal]\nSpawnedProcess=fromroot.exe\n")
    assert processes._spawned_loader_name(str(tmp_path)) == "fromconfig.exe"


# --- terminate/restart hardening --------------------------------------------------------

def test_terminate_reports_hung_process_and_continues(fake_windows):
    killed = []
    fake_windows.setattr(
        processes, "are_executables_running_in_folder",
        lambda folder: [(100, "C:\\VanillaMQ\\LV3XGukn.exe"), (101, "C:\\VanillaMQ\\EQBCS.exe")],
    )
    fake_windows.setattr(processes, "_post_wm_close", lambda pids: set())
    fake_windows.setattr(processes.psutil, "Process", lambda pid: _KillableProc(pid, killed))
    # PID 100 outlives the shared wait window: reported via the alive list, never fatal.
    fake_windows.setattr(
        processes.psutil, "wait_procs",
        lambda procs, timeout=None: (
            [p for p in procs if p.pid != 100],
            [p for p in procs if p.pid == 100],
        ),
    )

    fake_windows.setattr(processes, "_post_wm_close", lambda pids: set())
    processes.terminate_folder_processes("C:\\VanillaMQ")  # must not raise

    assert killed == [100, 101]  # the hung process didn't stop the batch


def test_terminate_wm_close_first_spares_clean_exiters(fake_windows):
    # A windowed app that obeys WM_CLOSE is never force-terminated; windowless (EQBCS) and
    # WM_CLOSE-ignoring apps still get a hard terminate.
    killed = []
    fake_windows.setattr(
        processes, "are_executables_running_in_folder",
        lambda folder: [
            (100, "C:\\VanillaMQ\\LV3XGukn.exe"),   # windowed, closes on WM_CLOSE
            (101, "C:\\VanillaMQ\\MacroQuest2.exe"),  # windowed, ignores WM_CLOSE
            (102, "C:\\VanillaMQ\\EQBCS.exe"),      # console, no window
        ],
    )
    fake_windows.setattr(processes.psutil, "Process", lambda pid: _KillableProc(pid, killed))
    # only the two windowed pids receive a WM_CLOSE
    fake_windows.setattr(processes, "_post_wm_close", lambda pids: {100, 101} & pids)

    def _wait_procs(procs, timeout=None):
        pids = {p.pid for p in procs}
        if 102 in pids:  # final wait over all targets: everyone's gone by now
            return list(procs), []
        # graceful window over the windowed subset: 100 exits, 101 hangs on
        return [p for p in procs if p.pid == 100], [p for p in procs if p.pid != 100]

    fake_windows.setattr(processes.psutil, "wait_procs", _wait_procs)

    processes.terminate_folder_processes("C:\\VanillaMQ")

    assert 100 not in killed          # closed cleanly, never force-terminated
    assert sorted(killed) == [101, 102]  # WM_CLOSE-ignorer + windowless app forced


def test_restart_refuses_relaunch_when_folder_not_clear(fake_windows):
    # An old loader copy survived termination (e.g. elevated MQ): relaunching would trip
    # MQ's blocking "exit the alternate loader" dialog, so restart must raise instead.
    fake_windows.setattr(processes, "get_eqgame_process_pids", lambda: [])
    fake_windows.setattr(processes, "_RESTART_LEFTOVER_GRACE_SEC", 0)
    fake_windows.setattr(processes, "terminate_folder_processes", lambda folder: None)
    fake_windows.setattr(processes, "_spawned_loader_processes", lambda folder: [])
    fake_windows.setattr(
        processes, "are_executables_running_in_folder",
        lambda folder: [(100, "C:\\VanillaMQ\\LV3XGukn.exe")],
    )
    ran = []
    fake_windows.setattr(processes, "run_executable", lambda *a, **k: ran.append(a) or True)

    with pytest.raises(RuntimeError):
        processes.restart_macroquest("C:\\VanillaMQ")

    assert ran == []


def _junction(tmp_path):
    """A real folder and a junction to it: the path psutil reports, and the one in settings."""
    import _winapi
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    _winapi.CreateJunction(str(real), str(link))
    return real, link


def _short_folder(tmp_path):
    """A folder by its 8.3 short path, which psutil keeps when a process is started through it."""
    import ctypes
    folder = tmp_path / "a long folder name"
    folder.mkdir()
    short = ctypes.create_unicode_buffer(260)
    ctypes.windll.kernel32.GetShortPathNameW(str(folder), short, len(short))
    if short.value in ("", str(folder)):
        pytest.skip("this drive doesn't make 8.3 short names")
    return short.value


def _run_exe(monkeypatch, exe):
    """Put an exe on disk and have psutil report it as the one running process."""
    with open(exe, "wb") as f:
        f.write(b"MZ")
    monkeypatch.setattr(processes.psutil, "process_iter", lambda attrs: [_FakeIterProc(str(exe))])


@windows_paths
def test_folder_executables_are_seen_through_a_junction(tmp_path, monkeypatch):
    """Missing one would change eqgame.exe while it runs, or restart MacroQuest over a live copy."""
    real, link = _junction(tmp_path)
    exe = str(real / "eqgame.exe")
    _run_exe(monkeypatch, exe)
    assert processes.are_executables_running_in_folder(str(link)) == [(100, exe)]


@windows_paths
def test_folder_executables_are_seen_through_a_short_path(tmp_path, monkeypatch):
    short = _short_folder(tmp_path)
    exe = os.path.join(short, "eqgame.exe")
    _run_exe(monkeypatch, exe)
    assert processes.are_executables_running_in_folder(short) == [(100, exe)]


@windows_paths
def test_folder_executables_leave_out_subfolders(tmp_path, monkeypatch):
    (tmp_path / "sub").mkdir()
    _run_exe(monkeypatch, str(tmp_path / "sub" / "eqgame.exe"))
    assert processes.are_executables_running_in_folder(str(tmp_path)) == []


@windows_paths
def test_session_running_is_seen_through_a_junction(tmp_path):
    """Missing it would start a second MacroQuest."""
    real, link = _junction(tmp_path)
    running = _norm_set(str(real / "MacroQuest.exe"))
    assert processes.macroquest_session_running(str(link), running) is True


@windows_paths
def test_executable_running_is_seen_through_a_junction(tmp_path):
    """Missing it would start a second EQBCS or MySEQ."""
    real, link = _junction(tmp_path)
    running = _norm_set(str(real / "EQBCS.exe"))
    assert processes.is_executable_running(str(link / "EQBCS.exe"), running) is True


@windows_paths
def test_session_running_is_seen_through_a_short_path(tmp_path):
    """Resolving the folder expands the short name, and psutil's path keeps it."""
    short = _short_folder(tmp_path)
    running = _norm_set(os.path.join(short, "MacroQuest.exe"))
    assert processes.macroquest_session_running(short, running) is True


@windows_paths
def test_executable_running_is_seen_through_a_short_path(tmp_path):
    exe = os.path.join(_short_folder(tmp_path), "EQBCS.exe")
    assert processes.is_executable_running(exe, _norm_set(exe)) is True


# --- resolve_post_update_launch_filtered ----------------------------------------------

def test_filter_skips_running_program_keeps_idle(monkeypatch, tmp_path):
    eqbcs = tmp_path / "EQBCS.exe"
    myseq = tmp_path / "MySEQ.exe"
    eqbcs.touch()
    myseq.touch()

    monkeypatch.setattr(
        shortcuts, "resolve_post_update_launch",
        lambda: [
            LaunchCommand([str(eqbcs)], str(tmp_path)),
            LaunchCommand([str(myseq)], str(tmp_path)),
        ],
    )
    # EQBCS is already running; MySEQ is not.
    filtered = shortcuts.resolve_post_update_launch_filtered(_norm_set(str(eqbcs)))
    assert filtered.to_run == [LaunchCommand([str(myseq)], str(tmp_path))]
    assert filtered.skipped == [str(eqbcs)]


def test_filter_always_runs_non_file_program(monkeypatch):
    # A custom powershell command: program token is "powershell", not a file on disk.
    custom = "powershell -NoProfile -File C:\\scripts\\go.ps1"
    monkeypatch.setattr(
        shortcuts, "resolve_post_update_launch", lambda: [LaunchCommand(custom)]
    )
    # Running programs are listed by full path, so a bare name never matches one, even with PowerShell open.
    running = _norm_set("C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe")

    filtered = shortcuts.resolve_post_update_launch_filtered(running)
    assert filtered.to_run == [LaunchCommand(custom)]
    assert filtered.skipped == []


# --- launch targets: the shortcuts that have a toggle in Settings ----------------------

def test_every_launch_choice_but_custom_is_a_shortcut():
    *programs, last = shortcuts.POST_UPDATE_LABELS
    assert all(shortcuts.find_runnable(key).key == key for key in programs)
    assert last == "custom"  # stays last in the settings row


def test_a_shortcut_without_a_toggle_is_not_a_launch_target(tmp_path, monkeypatch, capsys):
    """Both tables share a lookup, so "vvmq" or an alias like "bcs" would start too if not refused."""
    _install_settings(tmp_path, monkeypatch, env="LIVE", local_toml=(
        f'[DEFAULT]\nDOWNLOAD_FOLDER = "{tmp_path.as_posix()}"\n'
    ))
    mq = tmp_path / "VanillaMQ_LIVE"
    mq.mkdir()
    for exe in ("MacroQuest.exe", "EQBCS.exe"):
        (mq / exe).write_bytes(b"MZ")

    assert shortcuts._resolve_launch_target("eqbcs") == LaunchCommand([str(mq / "EQBCS.exe")], str(mq))
    for target in ("vvmq", "bcs"):
        assert shortcuts._resolve_launch_target(target) is None
        assert f"Unknown POST_UPDATE_LAUNCH target: {target}" in capsys.readouterr().out


def test_readme_loadout_resolves_every_target_in_order(tmp_path, monkeypatch):
    """The README's own example: two shortcuts around the user's command, started in the order listed."""
    _install_settings(tmp_path, monkeypatch, env="LIVE", local_toml=(
        f'[DEFAULT]\nDOWNLOAD_FOLDER = "{tmp_path.as_posix()}"\n'
        '[LIVE.POST_UPDATE_LAUNCH]\n'
        'targets = ["myseq", "custom", "eqbcs"]\n'
        "command = ['C:\\Python\\python.exe', 'C:\\redfetch\\after_update.py']\n"
    ))
    mq, seq = tmp_path / "VanillaMQ_LIVE", tmp_path / "MySEQ_LIVE"
    for folder, exe in ((mq, "EQBCS.exe"), (seq, "MySEQ.exe")):
        folder.mkdir()
        (folder / exe).write_bytes(b"MZ")

    assert shortcuts.resolve_post_update_launch() == [
        LaunchCommand([str(seq / "MySEQ.exe")], str(seq)),
        LaunchCommand(["C:\\Python\\python.exe", "C:\\redfetch\\after_update.py"]),
        LaunchCommand([str(mq / "EQBCS.exe")], str(mq)),
    ]


@pytest.mark.parametrize("command_toml, expected", [
    ("""'"C:\\My Scripts\\go.ps1" -Fast'""",
     'powershell -NoProfile -ExecutionPolicy Bypass -File "C:\\My Scripts\\go.ps1" -Fast'),
    ("['C:\\My Scripts\\go.ps1', '-Fast']",
     ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "C:\\My Scripts\\go.ps1", "-Fast"]),
    # Anything else goes to Windows as typed; splitting it like a Linux shell would eat the backslashes.
    ("""' C:\\Tools\\sync.exe --flag '""", "C:\\Tools\\sync.exe --flag"),
])
def test_custom_command_runs_as_typed_except_ps1(tmp_path, monkeypatch, command_toml, expected):
    """Windows won't start a .ps1 by itself, so a custom script goes to PowerShell, quoted path and all."""
    _install_settings(tmp_path, monkeypatch, env="LIVE", local_toml=(
        f"[LIVE.POST_UPDATE_LAUNCH]\ncommand = {command_toml}\n"
    ))
    assert shortcuts._resolve_launch_target("custom") == LaunchCommand(expected)


@pytest.mark.parametrize("command_toml", ["''", "'  '", "[]"])
def test_custom_without_a_command_is_skipped(tmp_path, monkeypatch, capsys, command_toml):
    """Ticking Custom in Settings doesn't ask for a command, so this is easy to reach."""
    _install_settings(tmp_path, monkeypatch, env="LIVE", local_toml=(
        f"[LIVE.POST_UPDATE_LAUNCH]\ncommand = {command_toml}\n"
    ))
    assert shortcuts._resolve_launch_target("custom") is None
    assert "no command is configured" in capsys.readouterr().out


# --- the emu patcher: resolved from the active server at launch time -------------------

def _install_emu_with_eq_folder(tmp_path, monkeypatch, active_server='ACTIVE_SERVER = "lazarus"'):
    """Real settings on the EMU client, with an EQ folder on disk."""
    eq = tmp_path / "EQ"
    eq.mkdir()
    _install_settings(tmp_path, monkeypatch, local_toml=(
        f'[EMU]\n{active_server}\nEQPATH = "{eq.as_posix()}"\n'
    ))
    return eq


def test_patcher_target_resolves_the_active_servers_own_patcher(tmp_path, monkeypatch):
    eq = _install_emu_with_eq_folder(tmp_path, monkeypatch)
    (eq / "LazarusPatcherCLI.exe").write_bytes(b"MZ")

    launch = shortcuts._resolve_launch_target("patcher")
    folder = eq.as_posix()
    assert launch == LaunchCommand(
        [os.path.join(folder, "LazarusPatcherCLI.exe")], folder, new_console=True
    )


def test_patcher_target_skips_until_the_patcher_is_on_disk(tmp_path, monkeypatch):
    _install_emu_with_eq_folder(tmp_path, monkeypatch)
    assert shortcuts._resolve_launch_target("patcher") is None


def test_patcher_target_skips_when_no_server_is_active(tmp_path, monkeypatch):
    _install_emu_with_eq_folder(tmp_path, monkeypatch, active_server="")
    assert shortcuts._resolve_launch_target("patcher") is None


# --- vvmq_was_updated: resource-level "did we write MacroQuest.exe" --------------------

def _item(resource_id, outcome):
    return ExecutionResultItem(
        target_key=f"/{resource_id}/", resource_id=resource_id, outcome=outcome, reason="outdated"
    )


@pytest.mark.parametrize(
    "items, vvmq_id, expected",
    [
        # mixed multi-item result: any() must pick the VVMQ item -> True
        ({"/60/": ("60", "downloaded"), "/25/": ("25", "downloaded")}, "60", True),
        # matching id but "skipped" (already-current) -> nothing written
        ({"/60/": ("60", "skipped")}, "60", False),
        # a downloaded non-VVMQ resource must not report the VVMQ write
        ({"/25/": ("25", "downloaded")}, "60", False),
        # no configured VVMQ id -> guard returns False
        ({"/60/": ("60", "downloaded")}, None, False),
    ],
)
def test_vvmq_was_updated(items, vvmq_id, expected):
    result = ExecutionResult(items={key: _item(*args) for key, args in items.items()})
    assert sync.vvmq_was_updated(result, vvmq_id) is expected


def test_sync_outcome_truthiness_tracks_success():
    # The compat contract for pre-existing ``if result:`` callers.
    assert bool(SyncOutcome(success=True)) is True
    assert bool(SyncOutcome(success=False, vvmq_updated=True)) is False


def test_sync_outcome_status_defaults_from_success():
    # status defaults from success so bare callers are unchanged, but busy/cancelled
    # stay distinguishable from a real failure without disturbing truthiness.
    assert SyncOutcome(success=True).status == "ok"
    assert SyncOutcome(success=False).status == "failed"
    assert SyncOutcome(success=False, status="busy").status == "busy"
    assert bool(SyncOutcome(success=False, status="cancelled")) is False


# --- post_update.decide: the resolved policy matrix -----------------------------------

@pytest.mark.parametrize(
    "success, vvmq_updated, mq_running, expected",
    [
        # MQ is running: restart only when there is a VVMQ/loader write.
        (True, True, True, post_update.Decision.RESTART),
        (False, True, True, post_update.Decision.RESTART),
        (True, False, True, post_update.Decision.NONE),
        (False, False, True, post_update.Decision.NONE),
        # MQ is down: a successful run can also act as a launcher.
        (True, True, False, post_update.Decision.COLD_START),
        (False, True, False, post_update.Decision.COLD_START),
        (True, False, False, post_update.Decision.COLD_START),
        # Fully failed runs with no VVMQ write stay silent.
        (False, False, False, post_update.Decision.NONE),
    ],
)
def test_decide(success, vvmq_updated, mq_running, expected):
    outcome = SyncOutcome(success=success, vvmq_updated=vvmq_updated)
    assert post_update.decide(outcome, mq_running=mq_running) is expected


# --- post_update.execute: the shared policy both surfaces adapt to ---------------------

class _AutoRunSettings:
    ENV = "LIVE"

    def __init__(self, value):
        self._value = value

    def from_env(self, env):
        return {"AUTO_RUN_VVMQ": self._value}


class FakeSurface:
    def __init__(self, *, restart_ok=True, cold_choice="yes", eq_close_ok=True):
        self.restart_ok = restart_ok
        self.cold_choice = cold_choice
        self.eq_close_ok = eq_close_ok
        self.notices: list[str] = []
        self.ui_synced: list[str] = []
        self.asked_restart = 0
        self.asked_cold = 0
        self.waited_eq = 0

    def notify(self, message, *, error=False):
        self.notices.append((message, error))

    async def confirm_restart(self):
        self.asked_restart += 1
        return self.restart_ok

    async def ask_cold_start(self):
        self.asked_cold += 1
        return self.cold_choice

    def auto_run_persisted(self, value):
        self.ui_synced.append(value)

    async def wait_for_eq_close(self):
        self.waited_eq += 1
        return self.eq_close_ok


SNAPSHOT = frozenset({"snapshot.exe"})
FRESH = frozenset({"fresh.exe"})


@pytest.fixture
def exec_env(monkeypatch):
    """Windows, non-CI, MQ configured, EQ not running, AUTO_RUN_VVMQ "ask"."""
    monkeypatch.delenv("CI", raising=False)
    # Not the real sys: asyncio may not have picked its event loop yet, and would pick Windows'.
    monkeypatch.setattr(post_update, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(post_update.config, "settings", _AutoRunSettings("ask"))
    monkeypatch.setattr(post_update.shortcuts, "macroquest_running", lambda running: False)

    calls = {"restarted": [], "started": [], "eq_pids": [], "persisted": [], "loadouts": [], "commands": []}
    monkeypatch.setattr(
        post_update.config, "update_setting",
        lambda keys, value, **k: calls["persisted"].append(value),
    )
    monkeypatch.setattr(post_update.processes, "get_eqgame_process_pids", lambda: calls["eq_pids"])
    monkeypatch.setattr(
        post_update.processes, "restart_macroquest", lambda folder: calls["restarted"].append(folder)
    )
    monkeypatch.setattr(
        post_update.processes, "run_executable",
        lambda folder, exe: calls["started"].append((folder, exe)) or True,
    )
    monkeypatch.setattr(post_update.processes, "running_executable_paths", lambda: FRESH)
    monkeypatch.setattr(
        post_update.processes, "run_command",
        lambda command, cwd=None, new_console=False: calls["commands"].append((command, cwd)) or True,
    )
    def _resolve_loadout(running):
        calls["loadouts"].append(running)
        return FilteredLaunch([], [])

    monkeypatch.setattr(post_update.shortcuts, "resolve_post_update_launch_filtered", _resolve_loadout)
    return monkeypatch, calls


def _execute(surface, decision, running=SNAPSHOT):
    pending = post_update.PendingOffer(decision, running, "C:\\VanillaMQ")
    asyncio.run(post_update.execute(pending, surface))


def test_execute_none_does_nothing(exec_env):
    monkeypatch, calls = exec_env
    surface = FakeSurface()
    _execute(surface, post_update.Decision.NONE)
    assert surface.asked_restart == 0 and surface.asked_cold == 0 and calls["loadouts"] == []


def test_execute_restart_uses_fresh_rescan_for_loadout(exec_env):
    monkeypatch, calls = exec_env
    surface = FakeSurface()
    _execute(surface, post_update.Decision.RESTART)
    assert calls["restarted"] == ["C:\\VanillaMQ"]
    assert surface.waited_eq == 0            # EQ wasn't running
    assert calls["loadouts"] == [FRESH]      # not the stale snapshot


@pytest.mark.parametrize("auto_run", ["always", "never"])
def test_execute_restart_always_asks_regardless_of_auto_run(exec_env, auto_run):
    # Hard constraint: AUTO_RUN_VVMQ auto-consents only to cold starts. A restart of a
    # running session always prompts, and "never" doesn't suppress the offer either.
    monkeypatch, calls = exec_env
    monkeypatch.setattr(post_update.config, "settings", _AutoRunSettings(auto_run))
    surface = FakeSurface()
    _execute(surface, post_update.Decision.RESTART)
    assert surface.asked_restart == 1 and surface.asked_cold == 0
    assert calls["restarted"] == ["C:\\VanillaMQ"]


def test_execute_restart_declined_notifies_and_stops(exec_env):
    monkeypatch, calls = exec_env
    surface = FakeSurface(restart_ok=False)
    _execute(surface, post_update.Decision.RESTART)
    assert calls["restarted"] == [] and calls["loadouts"] == []
    assert any("next time MacroQuest starts" in msg for msg, _ in surface.notices)


def test_execute_restart_waits_for_eq_then_proceeds(exec_env):
    monkeypatch, calls = exec_env
    calls["eq_pids"].append(200)
    surface = FakeSurface()
    _execute(surface, post_update.Decision.RESTART)
    assert surface.waited_eq == 1
    assert calls["restarted"] == ["C:\\VanillaMQ"]


def test_execute_eq_close_cancel_skips_restart(exec_env):
    monkeypatch, calls = exec_env
    calls["eq_pids"].append(200)
    surface = FakeSurface(eq_close_ok=False)
    _execute(surface, post_update.Decision.RESTART)
    assert calls["restarted"] == [] and calls["loadouts"] == []
    assert any("Restart skipped" in msg for msg, _ in surface.notices)


def test_execute_restart_failure_notifies_and_skips_loadout(exec_env):
    monkeypatch, calls = exec_env

    def _boom(folder):
        raise RuntimeError("still running")

    monkeypatch.setattr(post_update.processes, "restart_macroquest", _boom)
    surface = FakeSurface()
    _execute(surface, post_update.Decision.RESTART)
    assert calls["loadouts"] == []
    assert any("already applied" in msg and error for msg, error in surface.notices)


def test_execute_cold_start_aborts_when_mq_appeared_during_prompt(exec_env):
    # The user started MQ themselves while the prompt sat open: launching a second
    # loader would trip MQ's blocking alternate-loader dialog.
    monkeypatch, calls = exec_env
    monkeypatch.setattr(post_update.shortcuts, "macroquest_running", lambda running: True)
    surface = FakeSurface(cold_choice="yes")
    _execute(surface, post_update.Decision.COLD_START)
    assert calls["started"] == [] and calls["loadouts"] == []
    assert any("already running" in msg for msg, _ in surface.notices)


@pytest.mark.parametrize("auto_run", ["always", "Always"])  # hand-edits may vary case
def test_execute_cold_start_always_skips_prompt(exec_env, auto_run):
    monkeypatch, calls = exec_env
    monkeypatch.setattr(post_update.config, "settings", _AutoRunSettings(auto_run))
    surface = FakeSurface()
    _execute(surface, post_update.Decision.COLD_START)
    assert surface.asked_cold == 0
    assert calls["started"] == [("C:\\VanillaMQ", "MacroQuest.exe")]
    assert calls["loadouts"] == [FRESH]


def test_execute_cold_start_garbage_value_reads_as_ask(exec_env):
    # A stored value outside the tri-state vocabulary must ask, matching how
    # the TUI displays it — never silently suppress or auto-consent.
    monkeypatch, calls = exec_env
    monkeypatch.setattr(post_update.config, "settings", _AutoRunSettings("yeah"))
    surface = FakeSurface(cold_choice="yes")
    _execute(surface, post_update.Decision.COLD_START)
    assert surface.asked_cold == 1
    assert calls["started"] == [("C:\\VanillaMQ", "MacroQuest.exe")]


def test_execute_cold_start_never_is_silent_noop(exec_env):
    monkeypatch, calls = exec_env
    monkeypatch.setattr(post_update.config, "settings", _AutoRunSettings("never"))
    surface = FakeSurface()
    _execute(surface, post_update.Decision.COLD_START)
    assert surface.asked_cold == 0 and calls["started"] == []
    assert calls["loadouts"] == [] and surface.notices == []


def test_execute_cold_start_failure_notifies_and_skips_loadout(exec_env):
    monkeypatch, calls = exec_env

    def _boom(folder, exe):
        raise FileNotFoundError("MacroQuest.exe not found")

    monkeypatch.setattr(post_update.processes, "run_executable", _boom)
    surface = FakeSurface(cold_choice="yes")
    _execute(surface, post_update.Decision.COLD_START)
    assert calls["loadouts"] == []
    assert any("Failed to start MacroQuest" in msg and error for msg, error in surface.notices)


@pytest.mark.parametrize(
    "choice, starts, persisted",
    [("yes", True, []), ("no", False, []), ("always", True, ["always"]), ("never", False, ["never"])],
)
def test_execute_cold_start_choice_matrix(exec_env, choice, starts, persisted):
    monkeypatch, calls = exec_env
    surface = FakeSurface(cold_choice=choice)
    _execute(surface, post_update.Decision.COLD_START)
    assert (calls["started"] != []) is starts
    assert calls["persisted"] == persisted   # policy owns the config write
    assert surface.ui_synced == persisted    # surface only syncs its widgets
    assert (calls["loadouts"] != []) is starts


def test_execute_loadout_runs_commands_and_notifies_skips(exec_env):
    monkeypatch, calls = exec_env
    monkeypatch.setattr(
        post_update.shortcuts, "resolve_post_update_launch_filtered",
        lambda running: FilteredLaunch(
            [LaunchCommand(["C:\\x\\EQBCS.exe"], "C:\\x")], ["C:\\y\\MySEQ.exe"]
        ),
    )
    surface = FakeSurface(cold_choice="yes")
    _execute(surface, post_update.Decision.COLD_START)
    assert calls["commands"] == [(["C:\\x\\EQBCS.exe"], "C:\\x")]
    assert any("MySEQ.exe is already running" in msg for msg, _ in surface.notices)
    assert any(msg == "EQBCS.exe started." for msg, _ in surface.notices)


def test_loadout_adapter_forwards_shared_messages(monkeypatch):
    monkeypatch.setattr(
        post_update.shortcuts, "launch_loadout",
        lambda running=None: [
            shortcuts.LaunchMessage("EQBCS.exe started."),
            shortcuts.LaunchMessage("Failed to start bad: boom", is_error=True),
        ],
    )
    surface = FakeSurface()
    post_update._launch_loadout(surface, frozenset())
    assert surface.notices == [("EQBCS.exe started.", False), ("Failed to start bad: boom", True)]


def test_execute_cold_start_routes_loadout_through_shared_routine(exec_env):
    monkeypatch, calls = exec_env

    monkeypatch.setattr(
        post_update.shortcuts, "launch_loadout",
        lambda running=None: [shortcuts.LaunchMessage("sentinel")],
    )
    surface = FakeSurface(cold_choice="yes")
    _execute(surface, post_update.Decision.COLD_START)
    assert ("sentinel", False) in surface.notices


def test_execute_loadout_failure_notifies_and_continues(exec_env):
    monkeypatch, calls = exec_env
    monkeypatch.setattr(
        post_update.shortcuts, "resolve_post_update_launch_filtered",
        lambda running: FilteredLaunch(
            [LaunchCommand("missing-tool --flag"), LaunchCommand(["C:\\x\\EQBCS.exe"], "C:\\x")], []
        ),
    )

    def _run(command, cwd=None, new_console=False):
        if command == "missing-tool --flag":
            raise FileNotFoundError("missing-tool")
        calls["commands"].append((command, cwd))
        return True

    monkeypatch.setattr(post_update.processes, "run_command", _run)
    surface = FakeSurface(cold_choice="yes")
    _execute(surface, post_update.Decision.COLD_START)
    assert calls["commands"] == [(["C:\\x\\EQBCS.exe"], "C:\\x")]  # failure didn't stop the batch
    assert any("Failed to start missing-tool" in msg and error for msg, error in surface.notices)


# --- offer/prepare: the scan -> decide -> execute wiring -------------------------------

@pytest.mark.parametrize(
    "mq_running, expected",
    [(True, post_update.Decision.RESTART), (False, post_update.Decision.COLD_START)],
)
def test_offer_wires_scan_decision_and_folder(exec_env, mq_running, expected):
    monkeypatch, calls = exec_env
    monkeypatch.setattr(post_update.processes, "running_executable_paths", lambda: SNAPSHOT)
    monkeypatch.setattr(post_update.shortcuts, "macroquest_running", lambda running: mq_running)
    monkeypatch.setattr(post_update.utils, "get_vvmq_path", lambda: "C:\\VanillaMQ")
    monkeypatch.setattr(post_update.utils, "macroquest_installed", lambda: True)
    captured = {}

    async def _execute_spy(pending, surface):
        captured["pending"] = pending

    monkeypatch.setattr(post_update, "execute", _execute_spy)

    outcome = SyncOutcome(success=True, vvmq_updated=True)
    asyncio.run(post_update.offer(outcome, FakeSurface()))

    assert captured["pending"].decision is expected
    assert captured["pending"].running is SNAPSHOT   # the pre-prompt snapshot is what execute gets
    assert captured["pending"].mq_folder == "C:\\VanillaMQ"


def _scan_boom():
    raise AssertionError("the process scan must not run on a short-circuited prepare")


def test_prepare_non_windows_short_circuits(exec_env):
    monkeypatch, calls = exec_env
    monkeypatch.setattr(post_update.sys, "platform", "linux")
    monkeypatch.setattr(post_update.processes, "running_executable_paths", _scan_boom)
    pending = asyncio.run(post_update.prepare(SyncOutcome(success=True, vvmq_updated=True)))
    assert pending.decision is post_update.Decision.NONE
    assert pending.running is None and pending.mq_folder is None


def test_prepare_ci_short_circuits(exec_env):
    monkeypatch, calls = exec_env
    monkeypatch.setenv("CI", "true")
    monkeypatch.setattr(post_update.processes, "running_executable_paths", _scan_boom)
    pending = asyncio.run(post_update.prepare(SyncOutcome(success=True, vvmq_updated=True)))
    assert pending.decision is post_update.Decision.NONE


def test_prepare_offers_cold_start_on_successful_noop_when_mq_down(exec_env):
    """A successful no-op can still offer to launch MQ when MQ is down."""
    monkeypatch, calls = exec_env
    monkeypatch.setattr(post_update.processes, "running_executable_paths", lambda: SNAPSHOT)
    monkeypatch.setattr(post_update.shortcuts, "macroquest_running", lambda running: False)
    monkeypatch.setattr(post_update.utils, "get_vvmq_path", lambda: "C:\\VanillaMQ")
    monkeypatch.setattr(post_update.utils, "macroquest_installed", lambda: True)
    pending = asyncio.run(post_update.prepare(SyncOutcome(success=True, vvmq_updated=False)))
    assert pending.decision is post_update.Decision.COLD_START
    assert pending.running is SNAPSHOT and pending.mq_folder == "C:\\VanillaMQ"


@pytest.mark.parametrize("installed", [True, False])
def test_the_start_offer_needs_macroquest_in_the_folder(exec_env, tmp_path, installed):
    """A level 1 run leaves an empty MQ folder. Any build already there is still offered."""
    monkeypatch, calls = exec_env
    if installed:
        (tmp_path / "MacroQuest.exe").write_bytes(b"MZ")
    monkeypatch.setattr(post_update.utils, "get_vvmq_path", lambda settings_env=None: str(tmp_path))
    surface = FakeSurface()

    asyncio.run(post_update.offer(SyncOutcome(success=True), surface))

    assert surface.asked_cold == installed
    assert calls["started"] == ([(str(tmp_path), "MacroQuest.exe")] if installed else [])
    assert surface.notices == []


# --- CLI wiring: handle_download_watched_async hands off to post_update.offer ----------

def _run_watched(monkeypatch, outcome, mq_down=False):
    offered = []

    async def _mq_down(*a, **k):
        return mq_down

    async def _run_sync(*a, **k):
        return outcome

    async def _offer(outcome_arg, surface):
        offered.append((outcome_arg, surface))

    def _prompt_trap(*a, **k):
        pytest.fail("the watched-update flow must not prompt")

    monkeypatch.setattr(main.net, "is_mq_down", _mq_down)
    monkeypatch.setattr(main.sync, "run_sync", _run_sync)
    monkeypatch.setattr(main.post_update, "offer", _offer)
    monkeypatch.setattr("rich.prompt.Prompt.ask", _prompt_trap)
    monkeypatch.setattr("rich.prompt.Confirm.ask", _prompt_trap)
    result = asyncio.run(main.handle_download_watched_async("db", {}))
    return result, offered


def test_watched_flow_offers_post_update_on_success(monkeypatch):
    result, offered = _run_watched(monkeypatch, SyncOutcome(success=True, vvmq_updated=True))
    assert result is True
    assert len(offered) == 1
    assert isinstance(offered[0][1], main._CliPostUpdate)


def test_watched_flow_proceeds_when_mq_down(monkeypatch):
    """Patch day warns and proceeds — no confirm, no prompt (silent-update Phase 1)."""
    result, offered = _run_watched(
        monkeypatch, SyncOutcome(success=True, vvmq_updated=False), mq_down=True
    )
    assert result is True
    assert len(offered) == 1


def test_watched_flow_delegates_offer_on_partial_failure(monkeypatch):
    # Gating moved into prepare(): the CLI delegates unconditionally, so a run that
    # updated VVMQ but had an unrelated failure still reaches the offer, and result
    # keeps reporting the failure for the exit status.
    result, offered = _run_watched(monkeypatch, SyncOutcome(success=False, vvmq_updated=True))
    assert result is False
    assert len(offered) == 1


# --- the TUI's prompts and shortcut launcher ---------------------------------------------


@pytest.mark.parametrize("answer, restart", [("yes", True), ("no", False)])
def test_tui_restarts_macroquest_only_on_yes(answer, restart):
    from redfetch.tui_modals import _TuiPostUpdate

    async def push_screen_wait(screen):
        return answer

    surface = _TuiPostUpdate(SimpleNamespace(push_screen_wait=push_screen_wait))
    assert asyncio.run(surface.confirm_restart()) is restart


def test_tui_post_update_notices_keep_brackets(capsys):
    """They quote launch errors and paths, which markup would eat the [brackets] out of."""
    from redfetch.tui_modals import _TuiPostUpdate
    shown = []
    surface = _TuiPostUpdate(SimpleNamespace(notify=lambda msg, **kw: shown.append((msg, kw["markup"]))))
    surface.notify("Failed to start EQ [TAKP]", error=True)
    assert shown == [("Failed to start EQ [TAKP]", False)]

def test_tui_run_target_dispatches_startup_and_gates_reentry():
    from textual.worker import WorkerState
    from redfetch.tui import Redfetch

    runnable = SimpleNamespace(startup=lambda: None, label="Very Vanilla MQ")
    events = []
    idle = SimpleNamespace(
        STARTUP_GROUP=Redfetch.STARTUP_GROUP,
        workers=[],
        notify=lambda m, **k: events.append(("toast", m)),
        _startup_worker=lambda r: events.append(("worker", r)),
    )
    Redfetch.run_target(idle, runnable)
    assert events == [("worker", runnable)]

    live = SimpleNamespace(group=Redfetch.STARTUP_GROUP, state=WorkerState.RUNNING)
    busy = SimpleNamespace(
        STARTUP_GROUP=Redfetch.STARTUP_GROUP,
        workers=[live],
        notify=lambda m, **k: events.append(("toast", m)),
        _startup_worker=lambda r: events.append(("worker2", r)),
    )
    Redfetch.run_target(busy, runnable)
    assert ("worker2", runnable) not in events
    assert any("already starting" in m for kind, m in events if kind == "toast")
