"""Miscellaneous helpers, mostly path resolution and URL parsing."""

# Standard
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlparse

# Local
from redfetch import config

#
# path functions
#

def resolve_special_destination(special_resource: dict | None, download_folder: str) -> str | None:
    """Resolve a special resource destination path without side effects."""
    if not special_resource:
        return None
    custom_path = special_resource.get("custom_path")
    if custom_path:
        return os.path.normpath(os.path.realpath(custom_path))
    default_path = special_resource.get("default_path")
    if default_path:
        return os.path.normpath(os.path.join(download_folder, default_path))
    return None


def _resolve_current_special_path(resource_id: str, settings_env: str | None = None) -> str | None:
    """Resolve the path for a special resource, in the current environment by default."""
    settings = config.settings.from_env(settings_env) if settings_env else config.active_settings()
    return resolve_special_destination(
        settings.SPECIAL_RESOURCES.get(resource_id), settings.DOWNLOAD_FOLDER
    )


def is_safe_path(base_directory: str, target_path: str) -> bool:
    """Directory-traversal check; is_relative_to is False (not ValueError) across drives."""
    abs_base = os.path.realpath(base_directory)
    abs_target = os.path.realpath(target_path)
    return Path(abs_target).is_relative_to(abs_base)


def paths_overlap(first: str | None, second: str | None) -> bool:
    """True when either path contains the other, even through symlinks."""
    if not first or not second:  # an unset folder overlaps nothing
        return False
    return is_safe_path(first, second) or is_safe_path(second, first)


def nearest_dir(path: str) -> Path:
    """Closest existing directory at or above path, defaulting to home."""
    if path:
        for candidate in (Path(path), *Path(path).parents):
            if candidate.is_dir():
                return candidate
    return Path.home()


def get_current_vvmq_id(settings_env: str | None = None) -> str | None:
    env = (settings_env or config.settings.ENV).upper()
    for resource_id, env_name in config.VANILLA_MAP.items():
        if env_name.upper() == env:
            return str(resource_id)
    return None


def get_vvmq_path(settings_env: str | None = None) -> str | None:
    vvmq_id = get_current_vvmq_id(settings_env)
    if not vvmq_id:
        return None
    return _resolve_current_special_path(vvmq_id, settings_env)


def macroquest_installed(settings_env: str | None = None) -> bool:
    """True when the client's MQ folder holds MacroQuest.exe, whoever built it."""
    return validate_file_in_path(get_vvmq_path(settings_env), "MacroQuest.exe")


def is_auto_update_enabled() -> bool:
    """Whether silent runs may install updates."""
    try:
        return bool(config.active_settings().get("AUTO_UPDATE"))
    except Exception:
        return False


def get_current_myseq_id() -> str | None:
    current_env = config.settings.ENV.upper()
    for resource_id, env_name in config.MYSEQ_MAP.items():
        if env_name.upper() == current_env:
            return str(resource_id)
    return None


def get_myseq_path() -> str | None:
    myseq_id = get_current_myseq_id()
    if not myseq_id:
        return None
    return _resolve_current_special_path(myseq_id)


def get_current_download_folder() -> str:
    return os.path.normpath(config.active_settings().DOWNLOAD_FOLDER)


def get_eq_maps_status() -> str | None:
    """Get the status of EQ maps (Brewall's and Good's)."""
    special_resources = config.active_settings().SPECIAL_RESOURCES
    brewall_opt_in = special_resources.get(config.MAPS_MAP["brewall"], {}).get('opt_in', False)
    good_opt_in = special_resources.get(config.MAPS_MAP["good"], {}).get('opt_in', False)

    if brewall_opt_in and good_opt_in:
        return "all"
    elif brewall_opt_in:
        return "brewall"
    elif good_opt_in:
        return "good"
    else:
        return None


def set_eq_maps(choice: str | None) -> None:
    """Turn the map packs on or off."""
    for name, resource_id in config.MAPS_MAP.items():
        config.update_setting(["SPECIAL_RESOURCES", resource_id, "opt_in"], choice in (name, "all"))


UI_CATEGORY_URL = "https://www.redguides.com/community/resources/categories/user-interfaces.29/"


def maps_offer_wanted() -> bool:
    """True while maps could go somewhere."""
    settings = config.active_settings()
    return (
        validate_file_in_path(settings.get("EQPATH"), "eqgame.exe")
        and not get_eq_maps_status()
        and not settings.get("MAPS_OFFERED")
    )


def dismiss_maps_offer() -> None:
    """Never offer maps for this client again."""
    config.update_setting(["MAPS_OFFERED"], True)


def parse_resource_id(input_string: str) -> str:
    # Check if it's already a number
    if input_string.isdigit():
        return input_string

    # Parse the URL
    parsed_url = urlparse(input_string)

    # Check if it's a redguides.com URL
    if not parsed_url.netloc.endswith('redguides.com'):
        raise ValueError("Invalid URL: Neither a redguides.com URL nor a valid resource id")

    # Check if it's a thread URL
    if 'threads' in parsed_url.path:
        raise ValueError("Invalid URL: This appears to be a discussion thread, not a resource")

    # Extract the resource ID using regex
    match = re.search(r'\.(\d+)(?:/|$)', parsed_url.path)
    if match:
        return str(match.group(1))
    else:
        raise ValueError("Could not find a valid resource ID in the URL")


def validate_file_in_path(path: str | None, filename: str) -> bool:
    """Validate that the given path contains a specific file."""
    if not path:
        return False
    try:
        return os.path.isfile(os.path.join(path, filename))
    except (TypeError, ValueError):
        return False


#
# machine checks
#

DX9_INSTALLER_URL = "https://www.microsoft.com/download/details.aspx?id=35"
# eqgame.exe is 32-bit, so Windows keeps its DLLs in SysWOW64.
DX9_DLL_PATH = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "SysWOW64", "d3dx9_43.dll")


def dx9_missing() -> bool:
    """True when launching EverQuest would fail with a missing-d3dx9_43.dll error."""
    return sys.platform == "win32" and not os.path.isfile(DX9_DLL_PATH)


def dx9_notice_wanted() -> bool:
    """True when the DX9 warning should be shown at all."""
    return dx9_missing() and not config.active_settings().get("DX9_NOTICE_DISMISSED")


def dismiss_dx9_notice() -> None:
    """Silence the DX9 warning for good."""
    config.update_setting(["DX9_NOTICE_DISMISSED"], True)


WINDOWS_TERMINAL_GUIDE_URL = "https://www.redguides.com/community/threads/redfetch.92998/post-634938"


def in_old_console() -> bool:
    """True in the win 10 cmd prompt before Windows Terminal."""
    # Windows Terminal marks what it starts,
    if sys.platform != "win32" or os.environ.get("WT_SESSION"):
        return False
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32")
    user32 = ctypes.WinDLL("user32")
    kernel32.GetConsoleWindow.restype = wintypes.HWND
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]

    window = kernel32.GetConsoleWindow()
    name = ctypes.create_unicode_buffer(64)
    user32.GetClassNameW(window, name, len(name))
    # A terminal's own console is another class, or this one kept hidden.
    return name.value == "ConsoleWindowClass" and bool(user32.IsWindowVisible(window))


def terminal_offer_wanted() -> bool:
    """True when redfetch.exe is in the old console and the offer hasn't been dismissed."""
    return (
        not config.active_settings().get("TERMINAL_OFFERED")
        and config.own_pyapp_exe() is not None
        and in_old_console()
    )


def dismiss_terminal_offer() -> None:
    """Never offer Windows Terminal again, on any client."""
    config.update_setting(["TERMINAL_OFFERED"], True, env="DEFAULT")


def ensure_cooked_console() -> None:
    """Restore normal console input if the terminal's in raw mode."""
    if sys.platform != "win32":
        return
    import ctypes

    ENABLE_PROCESSED_INPUT = 0x0001
    ENABLE_LINE_INPUT = 0x0002
    ENABLE_ECHO_INPUT = 0x0004
    ENABLE_VIRTUAL_TERMINAL_INPUT = 0x0200
    STD_INPUT_HANDLE = -10

    kernel32 = ctypes.windll.kernel32
    handle = kernel32.GetStdHandle(STD_INPUT_HANDLE)
    mode = ctypes.c_uint32()
    if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
        return  # stdin isn't a console
    cooked = (
        mode.value | ENABLE_PROCESSED_INPUT | ENABLE_LINE_INPUT | ENABLE_ECHO_INPUT
    ) & ~ENABLE_VIRTUAL_TERMINAL_INPUT
    if cooked != mode.value:
        kernel32.SetConsoleMode(handle, cooked)
