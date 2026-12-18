"""Finds EverQuest folders on this PC and tells which client each one is for."""
# standard
import configparser
import os
import re
import sqlite3
import sys
from collections.abc import Iterable, Iterator, Mapping
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

# third-party
import pefile

# local
from redfetch import config
from redfetch import processes
from redfetch import utils

# Only import winreg on Windows
if sys.platform == 'win32':
    import winreg as reg
else:
    reg = None

# The build stamp in RoF2's eqgame.exe, May 10 2013.
ROF2_BUILD = 1368253839
# The login host in a RoF2 copy that has never been pointed at a server.
UNTOUCHED_ROF2_HOST = "eqlplogin1.everquest.com"
OLD_CLIENT = "OLD"  # an EverQuest folder that isn't for any of our clients

# Where a folder was found, as shown to the user.
AUTOLOGIN = "AutoLogin"
RUN_HISTORY = "Windows run history"
INSTALLED = "installed programs"
USUAL_PLACE = "usual folder"
RUNNING = "running now"

DECLINED_KEY = "EQPATH_DECLINED"

FIND_FOLDER_TIP = 'To find it, right-click your EverQuest shortcut and choose "Open file location".'

_RUN_HISTORY_KEYS = (
    r"Software\Classes\Local Settings\Software\Microsoft\Windows\Shell\MuiCache",
    r"Software\Microsoft\Windows NT\CurrentVersion\AppCompatFlags\Layers",
    r"Software\Microsoft\Windows NT\CurrentVersion\AppCompatFlags\Compatibility Assistant\Store",
)
# MuiCache adds a suffix to the path.
_RUN_HISTORY_NAME = re.compile(
    r"(.+)[\\/](?:eqgame|LaunchPad)\.exe(?:\.FriendlyAppName|\.ApplicationCompany)?", re.IGNORECASE
)
_UNINSTALL_KEY = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
_UNINSTALL_NAME = re.compile(r"DGC-EverQuest.*|Steam App 205710", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class Candidate:
    """An EverQuest folder, where it was found, and whether it's surely for the client asked about."""
    path: str
    source: str
    sure: bool


#
# one folder
#

def is_valid_eq_dir(path: str) -> bool:
    if not path:
        return False
    eqgame_path = os.path.join(path, "eqgame.exe")
    return os.path.isfile(eqgame_path)


def resolve_eq_dir(path: str) -> str | None:
    """The EverQuest folder meant by a path: itself, its parent, or the one child that is one."""
    if not path:
        return None
    folder = Path(os.path.abspath(path))
    for candidate in (folder, folder.parent):
        if is_valid_eq_dir(str(candidate)):
            return str(candidate)
    try:
        children = [child for child in folder.iterdir() if is_valid_eq_dir(str(child))]
    except OSError:
        return None
    return str(children[0]) if len(children) == 1 else None


def _build_stamp(folder: str) -> int | None:
    """When eqgame.exe was built, from its header."""
    try:
        with open(os.path.join(folder, "eqgame.exe"), "rb") as f:
            return pefile.PE(data=f.read(4096), fast_load=True).FILE_HEADER.TimeDateStamp
    except (OSError, pefile.PEFormatError):
        return None


def _login_host(folder: str) -> str:
    """The login server eqhost.txt names, without its port, or '' when it doesn't name just one."""
    parser = configparser.ConfigParser(interpolation=None)
    try:
        with open(os.path.join(folder, "eqhost.txt"), encoding="utf-8-sig", errors="replace") as f:
            parser.read_file(f)
    except (OSError, configparser.Error):
        return ""
    return parser.get("LoginServer", "Host", fallback="").partition(":")[0].strip().lower()


def client_type(folder: str) -> str | None:
    """The client a folder is for, OLD_CLIENT for none of ours, or None when it can't tell."""
    host = _login_host(folder)
    if _build_stamp(folder) == ROF2_BUILD:
        return OLD_CLIENT if host == UNTOUCHED_ROF2_HOST else "EMU"
    if not host:
        return None
    if not f".{host}".endswith(".everquest.com"):
        return "EMU"
    if "-live-" in host:
        return "LIVE"
    if "-test-" in host:
        return "TEST"
    return OLD_CLIENT


def other_client(folder: str, env: str) -> str | None:
    """The label of the client a folder is for, when that's a different one from env."""
    kind = client_type(folder)
    return config.ENVS.get(kind) if kind != env else None


#
# where to look
#

def read_autologin_eq_path(mq_config_dir: str | None, server_type: str) -> str | None:
    """The EverQuest folder AutoLogin has for a client, from its login.db."""
    if not mq_config_dir:
        return None
    db_path = os.path.join(mq_config_dir, "login.db")
    if not os.path.isfile(db_path):
        return None  # autologin maybe hasn't run

    try:
        with closing(sqlite3.connect(Path(db_path).as_uri() + "?mode=ro", uri=True)) as con:
            row = con.execute(
                "SELECT eq_path FROM server_types WHERE type = LOWER(?)", (server_type,)
            ).fetchone()
    except (sqlite3.Error, ValueError):
        return None  # locked or something

    candidate = row[0] if row else None
    return os.path.normpath(candidate) if is_valid_eq_dir(candidate) else None


def _open_key(hive: str, subkey: str, view: int):
    access = reg.KEY_READ | {32: reg.KEY_WOW64_32KEY, 64: reg.KEY_WOW64_64KEY}.get(view, 0)
    return reg.OpenKey(getattr(reg, hive), subkey, 0, access)


def _reg_values(hive: str, subkey: str, view: int = 0) -> dict[str, object]:
    """A registry key's values by name, or {}. view is 32 or 64 under HKLM."""
    if reg is None:
        return {}
    try:
        with _open_key(hive, subkey, view) as key:
            values = (reg.EnumValue(key, i) for i in range(reg.QueryInfoKey(key)[1]))
            return {name: data for name, data, _type in values}
    except OSError:
        return {}


def _reg_subkeys(hive: str, subkey: str, view: int = 0) -> list[str]:
    """The names of a registry key's subkeys, or []."""
    if reg is None:
        return []
    try:
        with _open_key(hive, subkey, view) as key:
            return [reg.EnumKey(key, i) for i in range(reg.QueryInfoKey(key)[0])]
    except OSError:
        return []


def _extract_dir_from_value(raw_value: object) -> str:
    """Turn uninstall/display value into a directory."""
    s = str(raw_value or "").strip().strip('"').strip()
    exe = s.lower().find(".exe")
    return os.path.dirname(s[:exe + 4]) if exe != -1 else s


def _run_history_folders() -> list[str]:
    """Folders of the EverQuest programs Windows remembers running; other programs are skipped."""
    matches = (
        _RUN_HISTORY_NAME.fullmatch(name)
        for subkey in _RUN_HISTORY_KEYS
        for name in _reg_values("HKEY_CURRENT_USER", subkey)
    )
    return [match[1] for match in matches if match]


def _installed_folders() -> list[str]:
    """Folders of the EverQuest installs Windows can uninstall."""
    folders = []
    for hive, view in (("HKEY_CURRENT_USER", 0), ("HKEY_LOCAL_MACHINE", 64), ("HKEY_LOCAL_MACHINE", 32)):
        for name in _reg_subkeys(hive, _UNINSTALL_KEY, view):
            if _UNINSTALL_NAME.fullmatch(name):
                values = _reg_values(hive, rf"{_UNINSTALL_KEY}\{name}", view)
                folders += [
                    _extract_dir_from_value(values.get(value))
                    for value in ("InstallLocation", "DisplayIcon", "UninstallString")
                ]
    return folders


def _usual_folders() -> list[str]:
    """Every folder in the places EverQuest installs to by default."""
    public = os.environ.get("PUBLIC")
    programs = os.environ.get("ProgramFiles(x86)")
    roots = []
    if public:
        roots += [Path(public, company, "Installed Games")
                  for company in ("Daybreak Game Company", "Sony Online Entertainment")]
    if programs:
        roots.append(Path(programs, "Steam", "steamapps", "common"))
    return [str(child) for root in roots for child in root.glob("*")]


def _running_folders() -> list[str]:
    """Folders of the EverQuests running now."""
    # These paths are lowercased; resolve() restores the folder's real spelling.
    return [
        str(Path(exe).resolve().parent)
        for exe in processes.running_executable_paths()
        if os.path.basename(exe).lower() == "eqgame.exe"
    ]


def _sources(env: str, mq_folder: str | None) -> Iterator[tuple[str, list[str | None]]]:
    """Each place to look, best first, read only when it's reached."""
    yield AUTOLOGIN, [read_autologin_eq_path(mq_folder and os.path.join(mq_folder, "config"), env)]
    yield RUN_HISTORY, _run_history_folders()
    yield INSTALLED, _installed_folders()
    yield USUAL_PLACE, _usual_folders()


#
# searching
#

def _screened(env: str, source: str, folders: Iterable[str | None],
              taken: Iterable[str], seen: set[Path]) -> list[Candidate]:
    """One source's folders that could be env's, skipping taken ones and any in seen."""
    kept = []
    for folder in folders:
        if not is_valid_eq_dir(folder):
            continue
        resolved = Path(folder).resolve()  # one folder can be spelled, or linked to, several ways
        if resolved in seen or any(utils.paths_overlap(folder, other) for other in taken):
            continue
        seen.add(resolved)
        kind = client_type(folder)
        # The user set AutoLogin's folder for this client, so eqhost.txt doesn't overrule it.
        sure = source == AUTOLOGIN or kind == env
        if sure or kind is None or source == RUNNING:
            kept.append(Candidate(os.path.normpath(folder), source, sure))
    return kept


def _last_played(candidates: list[Candidate]) -> list[Candidate]:
    """The folder with the newest game log, or all that tie."""
    def played(candidate: Candidate) -> float:
        try:
            return os.path.getmtime(os.path.join(candidate.path, "Logs", "dbg.txt"))
        except OSError:
            return 0

    times = [played(candidate) for candidate in candidates]
    return [candidate for candidate, time in zip(candidates, times) if time == max(times)]


def find_candidates(env: str, mq_folder: str | None, taken: Iterable[str] = (),
                    declined: Iterable[str] = ()) -> list[Candidate]:
    """The last-played sure match from the first source that has one, else every unsure folder."""
    seen = {Path(folder).resolve() for folder in declined}
    unsure = []
    for source, folders in _sources(env, mq_folder):
        found = _screened(env, source, folders, taken, seen)
        sure = [candidate for candidate in found if candidate.sure]
        if sure:
            return _last_played(sure)
        unsure += found
    return unsure


def find_all(env: str, mq_folder: str | None, taken: Iterable[str], current: str) -> list[Candidate]:
    """Every folder found except the current one, a running EverQuest first."""
    seen = {Path(current).resolve()} if current else set()
    found = _screened(env, RUNNING, _running_folders(), taken, seen)
    for source, folders in _sources(env, mq_folder):
        found += _screened(env, source, folders, taken, seen)
    return found


def settled(candidates: list[Candidate]) -> Candidate | None:
    """The one sure match, when there's nothing to ask."""
    return candidates[0] if len(candidates) == 1 and candidates[0].sure else None


#
# going by the settings
#

def _taken_folders(env: str, tables: Mapping[str, Mapping]) -> list[str]:
    """Folders another client or server uses, and the clean RoF2 copy."""
    taken = []
    for other, table in tables.items():
        if other != env:
            taken.append(table.get("EQPATH"))
        taken += [entry.get("eqpath") for entry in (table.get("SERVERS") or {}).values()]
        clean_source = table.get("CLEAN_SOURCE")
        if clean_source and os.path.isdir(clean_source):  # an archive can sit inside a live folder
            taken.append(clean_source)
    return [folder for folder in taken if folder]


def search_for(env: str, tables: Mapping[str, Mapping], mq_folder: str | None) -> list[Candidate]:
    """Folders to offer a client that has no EverQuest folder; [] when it has one or a server is active."""
    table = tables[env]
    if is_valid_eq_dir(table.get("EQPATH")):
        return []
    if env in config.MULTI_SERVER_ENVS and table.get("ACTIVE_SERVER"):
        return []  # a named server has its own folder
    return find_candidates(
        env, mq_folder, _taken_folders(env, tables), table.get(DECLINED_KEY) or []
    )


def _loaded_tables() -> dict[str, Mapping]:
    return {env: config.settings.from_env(env) for env in config.ENVS}


def search(env: str) -> list[Candidate]:
    """Folders to offer a client that has no EverQuest folder, going by the loaded settings."""
    return search_for(env, _loaded_tables(), utils.get_vvmq_path(env))


def detect(env: str) -> list[Candidate]:
    """Every folder that could replace the one in use, going by the loaded settings."""
    tables = _loaded_tables()
    return find_all(
        env, utils.get_vvmq_path(env), _taken_folders(env, tables), tables[env].get("EQPATH") or ""
    )


def decline(env: str, candidates: Iterable[Candidate]) -> None:
    """Never offer these folders for a client again."""
    declined = config.settings.from_env(env).get(DECLINED_KEY) or []
    config.update_setting(
        [DECLINED_KEY], [*declined, *(candidate.path for candidate in candidates)], env=env
    )
