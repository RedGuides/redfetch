"""Shared shortcut registry for the TUI and CLI, and what starts along with MacroQuest."""
from __future__ import annotations

# standard
import ntpath
import os
import re
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

# local
from redfetch import config
from redfetch import processes
from redfetch import servers
from redfetch import utils


# EverQuest's login-server file, named once so the shortcut and the reader can't drift.
EQHOST_FILENAME = "eqhost.txt"

# A commented-out "#Host=old:5999" doesn't match.
_HOST_LINE_RE = re.compile(r"^[ \t]*Host[ \t]*=[ \t]*(\S+)", re.IGNORECASE | re.MULTILINE)


def read_login_server(eqpath: str | None) -> str:
    """The login server a folder's eqhost.txt names, or "" when it names none."""
    if not eqpath:
        return ""
    try:
        raw = Path(eqpath, EQHOST_FILENAME).read_bytes()
    except OSError:
        return ""
    # Users edit this file by hand, so allow a BOM and bad bytes.
    match = _HOST_LINE_RE.search(raw.decode("utf-8-sig", errors="replace"))
    return match.group(1) if match else ""


# ---- resolvers -------------------------------------------------------------
# Resolve paths lazily so --client can switch environments before launch.

def _eq_dir() -> str | None:
    # On a multi-server env this is the active server's path — servers.py swaps it.
    return config.active_settings().get("EQPATH") or None


def _vvmq_config_dir() -> str | None:
    """MacroQuest config folder."""
    vvmq = utils.get_vvmq_path()
    return os.path.join(vvmq, "config") if vvmq else None


def _redfetch_config_dir() -> str | None:
    return config.config_dir


def _ensure_redfetch_config() -> None:
    """Ensure settings.local.toml exists."""
    config.ensure_config_file_exists(
        os.path.join(config.config_dir, "settings.local.toml")
    )


def _seed_meshgen_ini() -> None:
    """Seed MeshGenerator's first-run paths if needed and possible."""
    if os.name != "nt":
        return
    vvmq = utils.get_vvmq_path()  # also the folder MeshGenerator.exe launches from
    if not vvmq or not os.path.isdir(vvmq):
        return

    import pywintypes
    import win32api  # profile API is "legacy" per MS, but the INI is MeshGenerator's contract

    try:
        ini = os.path.join(vvmq, "config", "MeshGenerator.ini")
        os.makedirs(os.path.dirname(ini), exist_ok=True)

        def _seed_if_empty(key: str, value: str | None) -> None:
            if not value:
                return
            if not win32api.GetProfileVal("General", key, "", ini):
                win32api.WriteProfileVal("General", key, value, ini)

        _seed_if_empty("Output Path", vvmq)         # MQ folder = mesh output root
        _seed_if_empty("EverQuest Path", _eq_dir())
    except (OSError, pywintypes.error):  # pywintypes.error is not an OSError
        pass  # unwritable config dir, etc. — MeshGenerator will just prompt as before


def _patcher_exe() -> str:
    """The active server's patcher file name, or "" when it has none or the name isn't a bare file name."""
    exe = servers.active_server_context(config.settings.ENV).patcher_exe
    return exe if servers.is_bare_file_name(exe) else ""


def _patcher_visible() -> bool:
    """No exe to name means no patcher to show."""
    return bool(_patcher_exe())


def _launchpad_visible() -> bool:
    """LaunchPad updates the Live and Test clients."""
    return not servers.is_multi_server(config.settings.ENV)


def _eqhost_tooltip() -> str:
    """Name the login server the file points at."""
    host = read_login_server(_eq_dir())
    return f"Currently pointed at {host}." if host else ""


# ---- executables: `redfetch run <key>` -------------------------------------

@dataclass(frozen=True)
class Runnable:
    key: str
    label: str                                  # TUI label
    executable: str
    resolve_dir: Callable[[], str | None]
    args: tuple[str, ...] = ()
    aliases: tuple[str, ...] = ()
    tooltip: str = ""
    hint: str = ""                              # the tooltip said shorter, where it runs past one line
    prepare: Callable[[], None] | None = None   # optional pre-launch hook
    startup: Callable[[], StartupResult] | None = None
    # Per-server entries can't name their exe up front
    resolve_executable: Callable[[], str] | None = None
    visible: Callable[[], bool] | None = None   # entries that aren't for every client/server
    new_console: bool = False                   # console apps need their own window


RUNNABLES: tuple[Runnable, ...] = (
    Runnable(
        "vvmq", "Very Vanilla MQ 🍦", "MacroQuest.exe", utils.get_vvmq_path,
        aliases=("vv", "mq", "macroquest"),
        tooltip="The legendary add-on platform for EverQuest, plus any post-update selections.",
        hint="Add-on platform for EverQuest, plus what starts with it",
        startup=lambda: start_vvmq(),
    ),
    Runnable(
        "meshgenerator", "MeshGenerator 🌐", "MeshGenerator.exe", utils.get_vvmq_path,
        aliases=("mesh", "meshgen"),
        tooltip="Generate your own EQ zone navmeshes for MQNav.",
        prepare=_seed_meshgen_ini,
    ),
    Runnable(
        "eqbcs", "EQBCS 💬", "EQBCS.exe", utils.get_vvmq_path,
        aliases=("bcs",),
        tooltip="The server for EQ Box Chat (MQ2EQBC).",
    ),
    Runnable(
        "launchpad", "EQ LaunchPad 🐲", "LaunchPad.exe", _eq_dir,
        aliases=("eqlp", "eq"),
        tooltip="The official launcher and updater for EverQuest.",
        visible=_launchpad_visible,
    ),
    Runnable(
        "eqgame", "EQGame 🐲🩹", "eqgame.exe", _eq_dir, args=("patchme",),
        aliases=("eqclient",),
        tooltip="Run EverQuest *WITHOUT* updating. (aka PATCHME).",
    ),
    Runnable(
        "patcher", "Emu Patcher 🩹", "", _eq_dir,
        tooltip="Run the emu server's own patcher.",
        resolve_executable=_patcher_exe,
        visible=_patcher_visible,
        new_console=True,
    ),
    Runnable(
        "myseq", "MySEQ 📍", "MySEQ.exe", utils.get_myseq_path,
        aliases=("seq",),
        tooltip="A real-time map viewer for EverQuest.",
    ),
)


# ---- folders & files: `redfetch open <key>` --------------------------------

@dataclass(frozen=True)
class Openable:
    key: str
    label: str
    resolve_dir: Callable[[], str | None]
    filename: str | None = None                 # None opens the folder
    aliases: tuple[str, ...] = ()
    tooltip: str = ""
    prepare: Callable[[], None] | None = None   # optional pre-open hook
    css: str = "folder"                         # TUI class
    # Entries whose tooltip can only be written once the file has been read
    resolve_tooltip: Callable[[], str] | None = None


OPENABLES: tuple[Openable, ...] = (
    # folders
    Openable(
        "downloads", "Downloads 📦", utils.get_current_download_folder,
        aliases=("dl",), tooltip="Open redfetch downloads folder",
    ),
    Openable(
        "vvmq", "Very Vanilla MQ 🍦", utils.get_vvmq_path,
        aliases=("vv", "mq"), tooltip="Open MacroQuest folder",
    ),
    Openable(
        "eq", "EverQuest 🐲", _eq_dir,
        tooltip="Open EverQuest game folder",
    ),
    Openable(
        "myseq", "MySEQ 📍", utils.get_myseq_path,
        aliases=("seq",), tooltip="Open MySEQ folder",
    ),
    # files
    Openable(
        "config", "settings.local.toml 📦", _redfetch_config_dir, "settings.local.toml",
        aliases=("settings",), css="file", prepare=_ensure_redfetch_config,
        tooltip="Open the redfetch config file.",
    ),
    Openable(
        "mq-config", "MacroQuest.ini 🍦", _vvmq_config_dir, "MacroQuest.ini",
        aliases=("mqini",), css="file", tooltip="Open VV MQ's config file.",
    ),
    Openable(
        "eq-config", "eqclient.ini 🐲", _eq_dir, "eqclient.ini",
        css="file", tooltip="Open EverQuest's config file.",
    ),
    Openable(
        "eqhost", "eqhost.txt 🐲", _eq_dir, EQHOST_FILENAME,
        css="file", tooltip="Open EverQuest's eqhost.txt.",
        resolve_tooltip=_eqhost_tooltip,
    ),
)


# ---- lookup ----------------------------------------------------------------

_RUN_BY_NAME: dict[str, Runnable] = {
    name: r for r in RUNNABLES for name in (r.key, *r.aliases)
}
_OPEN_BY_NAME: dict[str, Openable] = {
    name: o for o in OPENABLES for name in (o.key, *o.aliases)
}


def find_runnable(name: str) -> Runnable | None:
    return _RUN_BY_NAME.get(name.strip().lower())


def find_openable(name: str) -> Openable | None:
    return _OPEN_BY_NAME.get(name.strip().lower())


# ---- resolution (static fields, or per-server callables) -------------------

def runnable_executable(r: Runnable) -> str:
    """The file to launch. "" when this client and server have none."""
    return r.resolve_executable() if r.resolve_executable else r.executable


def runnable_tooltip(r: Runnable) -> str:
    """Lead each tooltip with the exe name."""
    # ASCII dash: this same string goes to the `redfetch run` table on legacy consoles.
    return " - ".join(p for p in (runnable_executable(r), r.tooltip) if p)


def runnable_hint(r: Runnable) -> str:
    """One line about it for the TUI, where the row already names it."""
    return r.hint or r.tooltip


def openable_tooltip(o: Openable) -> str:
    """The hover text, falling back to the static one when nothing resolves."""
    return (o.resolve_tooltip() if o.resolve_tooltip else "") or o.tooltip


# ---- availability ----------------------------------------------------------

def runnable_visible(r: Runnable) -> bool:
    """False for an entry that doesn't apply to the active client and server."""
    return r.visible() if r.visible else True


def runnable_available(r: Runnable) -> bool:
    return utils.validate_file_in_path(r.resolve_dir(), runnable_executable(r))


def openable_available(o: Openable) -> bool:
    folder = o.resolve_dir()
    if not folder:
        return False
    if o.filename:
        return utils.validate_file_in_path(folder, o.filename)
    return os.path.isdir(folder)


# ---- launch: just the program ----------------------------------------------

def run(r: Runnable, extra: Sequence[str] | None = None) -> None:
    """Launch a registered executable."""
    executable = runnable_executable(r)
    if not executable:
        raise ValueError(f"Your active client and server have no {r.key} to run.")
    if r.prepare:
        r.prepare()
    processes.run_executable(
        r.resolve_dir(), executable, [*r.args, *(extra or [])], new_console=r.new_console
    )


# ---- post-update launch: what starts along with MacroQuest -----------------

# "Also start post-update" toggles: RUNNABLES keys, then the user's own command.
POST_UPDATE_LABELS = {
    "eqbcs": "EQBCS",
    "myseq": "MySEQ",
    "patcher": "Emu Patcher",
    "custom": "Custom",
}


def get_post_update_targets(env: str | None = None) -> list[str]:
    """Return enabled post-update targets for ``env`` (``targets``, or legacy ``target``)."""
    env = env or config.settings.ENV
    cfg = config.settings.from_env(env).get("POST_UPDATE_LAUNCH", {})
    raw = cfg.get("targets")
    if raw is None:
        single = cfg.get("target")
        raw = [single] if single else []
    elif isinstance(raw, str):
        raw = [raw]

    result: list[str] = []
    for item in raw:
        value = str(item).strip().lower()
        if value and value != "none" and value not in result:
            result.append(value)
    return result


@dataclass(frozen=True, slots=True)
class LaunchCommand:
    """A resolved post-update launch."""
    command: list[str] | str    # argv, or a Windows command line for custom targets
    cwd: str | None = None
    new_console: bool = False   # console programs need their own window

    @property
    def program(self) -> str:
        """The program (first token) of the command."""
        if not isinstance(self.command, str):
            return self.command[0]
        if self.command.startswith('"'):
            return self.command[1:].partition('"')[0]
        return self.command.split(None, 1)[0]


@dataclass(frozen=True, slots=True)
class FilteredLaunch:
    """A launch plan split by what's already running."""
    to_run: list[LaunchCommand]
    skipped: list[str]          # paths of programs already running


def _resolve_launch_target(target: str) -> LaunchCommand | None:
    """Launch command for ``target``, or None to skip it."""
    if target not in POST_UPDATE_LABELS:
        print(f"Unknown POST_UPDATE_LAUNCH target: {target}; skipping.")
        return None
    if target != "custom":
        r = find_runnable(target)
        folder, exe = r.resolve_dir(), runnable_executable(r)
        if not utils.validate_file_in_path(folder, exe):
            return None
        return LaunchCommand([os.path.join(folder, exe)], folder, new_console=r.new_console)

    command = config.active_settings().get("POST_UPDATE_LAUNCH", {}).get("command")
    if isinstance(command, str):
        command = command.strip()
    if not command:
        print("Post-update launch is set to Custom, but no command is configured; skipping.")
        return None
    launch = LaunchCommand(command if isinstance(command, str) else [str(part) for part in command])
    if not launch.program.lower().endswith(".ps1"):
        return launch
    powershell = "powershell -NoProfile -ExecutionPolicy Bypass -File"
    if isinstance(command, str):
        return LaunchCommand(f"{powershell} {command}")
    return LaunchCommand([*powershell.split(), *launch.command])


def resolve_post_update_launch() -> list[LaunchCommand]:
    """Resolve enabled targets to launch commands, skipping unresolvable ones."""
    launches = (_resolve_launch_target(target) for target in get_post_update_targets())
    return [launch for launch in launches if launch]


def resolve_post_update_launch_filtered(running: set[str]) -> FilteredLaunch:
    """Split the launch plan by which programs are already running."""
    to_run: list[LaunchCommand] = []
    skipped: list[str] = []
    for launch in resolve_post_update_launch():
        if processes.is_executable_running(launch.program, running):
            skipped.append(launch.program)
        else:
            to_run.append(launch)
    return FilteredLaunch(to_run, skipped)


def macroquest_running(running: set[str]) -> bool:
    """True when the active client's MacroQuest is running, as MacroQuest.exe or under a random name."""
    vvmq = utils.get_vvmq_path()
    return bool(vvmq) and processes.macroquest_session_running(vvmq, running)


class LaunchMessage(NamedTuple):
    text: str
    is_error: bool = False


@dataclass(slots=True)
class StartupResult:
    messages: list[LaunchMessage]
    mq_up: bool


def launch_loadout(running: set[str]) -> list[LaunchMessage]:
    """Start configured companion programs."""
    filtered = resolve_post_update_launch_filtered(running)
    messages: list[LaunchMessage] = []
    for program in filtered.skipped:
        messages.append(LaunchMessage(f"{ntpath.basename(program)} is already running; not starting another."))
    for launch in filtered.to_run:
        label = ntpath.basename(launch.program) or "post-update program"
        try:
            processes.run_command(launch.command, launch.cwd, new_console=launch.new_console)
            messages.append(LaunchMessage(f"{label} started."))
        except Exception as exc:
            messages.append(LaunchMessage(f"Failed to start {label}: {exc}", is_error=True))
    return messages


def start_vvmq(running: set[str] | None = None) -> StartupResult:
    """Start MacroQuest and its configured companions."""
    if sys.platform != "win32":
        return StartupResult(
            [LaunchMessage("Starting MacroQuest is only supported on Windows.", is_error=True)], mq_up=False
        )
    mq_folder = utils.get_vvmq_path()
    if not mq_folder:
        return StartupResult(
            [LaunchMessage("MacroQuest path not found. Please check your configuration.", is_error=True)],
            mq_up=False,
        )
    if running is None:
        running = processes.running_executable_paths()

    messages: list[LaunchMessage] = []
    if not macroquest_running(running):
        try:
            processes.run_executable(mq_folder, "MacroQuest.exe")
            messages.append(LaunchMessage("MacroQuest started."))
        except Exception as exc:
            messages.append(LaunchMessage(f"Failed to start MacroQuest: {exc}", is_error=True))
            return StartupResult(messages, mq_up=False)
    else:
        messages.append(LaunchMessage("MacroQuest is already running; not starting another."))

    messages += launch_loadout(running)
    return StartupResult(messages, mq_up=True)


# ---- open: folders & files ---------------------------------------------------

def open_target(o: Openable) -> str:
    """Open a registered folder or file."""
    folder = o.resolve_dir()
    if not folder:
        raise FileNotFoundError(f"Path not set for {o.key!r}.")
    if o.prepare:
        o.prepare()
    if o.filename is None:
        processes.open_folder(folder)
        return ""
    return processes.open_file(folder, o.filename)
