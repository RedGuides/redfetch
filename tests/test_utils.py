"""The machine checks: the DX9 notice's one file, and which console redfetch.exe is in."""
import sys

import pytest

from redfetch import config
from redfetch import utils

from conftest import _install_settings


def test_dx9_missing_when_the_dll_is_absent(tmp_path, monkeypatch):
    monkeypatch.setattr(utils.sys, "platform", "win32")
    monkeypatch.setattr(utils, "DX9_DLL_PATH", str(tmp_path / "d3dx9_43.dll"))
    assert utils.dx9_missing()


def test_dx9_present_when_the_dll_exists(tmp_path, monkeypatch):
    monkeypatch.setattr(utils.sys, "platform", "win32")
    dll = tmp_path / "d3dx9_43.dll"
    dll.write_bytes(b"")
    monkeypatch.setattr(utils, "DX9_DLL_PATH", str(dll))
    assert not utils.dx9_missing()


def test_dx9_is_never_missing_off_windows(tmp_path, monkeypatch):
    """The DLL's path is a Windows one, so anywhere else the warning would always show."""
    monkeypatch.setattr(utils.sys, "platform", "linux")
    monkeypatch.setattr(utils, "DX9_DLL_PATH", str(tmp_path / "d3dx9_43.dll"))
    assert not utils.dx9_missing()


def test_ensure_cooked_console_tolerates_no_console():
    utils.ensure_cooked_console()  # piped stdin: must be a silent no-op


# --- the old console -----------------------------------------------------------


@pytest.mark.skipif(sys.platform != "win32", reason="it asks Windows")
def test_asking_windows_about_the_window_gives_an_answer(monkeypatch):
    """The one test that makes the real ctypes calls. Which answer is right depends on where
    the tests run, so this only pins that there is one.

    WT_SESSION alone can't decide it: an exe double-clicked on Windows 11 is handed to
    Windows Terminal after it has started, too late for the variable. The console window's
    class says where it is: ConsoleWindowClass in the old console, PseudoConsoleWindow in a
    terminal. Measured on Windows 11 build 26300, 2026-12-18."""
    monkeypatch.delenv("WT_SESSION", raising=False)
    assert utils.in_old_console() in (True, False)


def test_windows_terminal_is_offered_once_for_every_client(tmp_path, monkeypatch):
    """The maps and DX9 flags are kept per client. This one is about the PC, and a band
    dismissed on Live would otherwise be back on Test and again on RoF2."""
    _install_settings(tmp_path, monkeypatch, env="LIVE")
    monkeypatch.setattr(config, "write_env_to_file", lambda env: None)
    monkeypatch.setattr(utils, "in_old_console", lambda: True)
    monkeypatch.setattr(utils.config, "own_pyapp_exe", lambda: r"C:\Apps\redfetch.exe")
    assert utils.terminal_offer_wanted()

    utils.dismiss_terminal_offer()
    assert not utils.terminal_offer_wanted()
    config.switch_environment("EMU")
    assert not utils.terminal_offer_wanted()
