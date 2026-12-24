"""Helpers shared across the test suite."""
import os
import struct

import pytest
from dynaconf import Dynaconf
from rich.text import Text

from redfetch import config
from redfetch import detecteq
from redfetch import runtime_errors
from redfetch.sync_types import ExecutionPlan, PlannedAction


def flat_output(result):
    """CLI output as plain text: ANSI styling stripped, rich's box wrapping collapsed."""
    return " ".join(Text.from_ansi(result.output).plain.replace("│", " ").split())


def _install_settings(tmp_path, monkeypatch, local_toml="", bundle_toml=None, env="EMU",
                      current_env=None):
    """Install a real Dynaconf instance backed by temporary settings files.

    A fixture bundle also swaps config._base_settings_cache, so mutator tests
    prune/validate against the fixture rather than the real bundle.
    """
    monkeypatch.setenv("REDFETCH_DATA_DIR", str(tmp_path))
    if current_env:
        monkeypatch.setenv("REDFETCH_ENV", current_env)
    if bundle_toml is None:
        bundle = os.path.join(config.script_dir, "settings.toml")
    else:
        bundle_file = tmp_path / "bundle.toml"
        bundle_file.write_text(bundle_toml, encoding="utf-8")
        bundle = str(bundle_file)
        fixture_base = Dynaconf(
            settings_files=[bundle],
            environments=True,
            merge_enabled=True,
            env_switcher="REDFETCH_ENV",
        )
        monkeypatch.setattr(config, "_base_settings_cache", fixture_base)
    local = tmp_path / "settings.local.toml"
    local.write_text(local_toml, encoding="utf-8")
    real = Dynaconf(
        settings_files=[bundle, str(local)],
        environments=True,
        merge_enabled=True,
        env_switcher="REDFETCH_ENV",
    )
    real.ENV = env
    monkeypatch.setattr(config, "settings", real)
    monkeypatch.setattr(config, "config_dir", str(tmp_path))
    return real


@pytest.fixture(autouse=True)
def no_real_everquest(monkeypatch):
    """Hide this PC's own EverQuest folders: a blank EQPATH is searched for at every start,
    so an unfaked test would find, and save, the developer's."""
    monkeypatch.setattr(detecteq, "reg", None)
    monkeypatch.setattr(detecteq, "_usual_folders", list)
    monkeypatch.setattr(detecteq, "_running_folders", list)


@pytest.fixture(autouse=True)
def no_error_dialog(monkeypatch):
    """Keep a crash in the test's own output: hatch.exe is a PyApp binary, so under `hatch test`
    redfetch takes itself for redfetch.exe and opens a message box that waits for a click."""
    monkeypatch.setattr(runtime_errors, "_show_windows_error_dialog", lambda message: None)


@pytest.fixture
def live_settings(tmp_path, monkeypatch):
    """The bundled settings on Live, with every folder under tmp_path."""
    return _install_settings(tmp_path, monkeypatch, env="LIVE")


class FakeInput:
    def __init__(self, value=""):
        self.value = value


def _eq_folder(tmp_path, name="EQ"):
    """A folder the real eqgame.exe gates accept."""
    folder = tmp_path / name
    folder.mkdir()
    (folder / "eqgame.exe").write_bytes(b"MZ")
    return folder


@pytest.fixture
def archive(tmp_path):
    """A stand-in for a clean RoF2 copy."""
    path = tmp_path / "RoF2.zip"
    path.write_bytes(b"PK")
    return path


def _pe_bytes(*, laa_on=False):
    """A minimal 32-bit PE that pefile can parse."""
    chars = 0x0102 | (0x0020 if laa_on else 0)
    e_lfanew = 0x80
    dos = (b"MZ" + b"\x00" * 58 + struct.pack("<I", e_lfanew)).ljust(e_lfanew, b"\x00")
    coff = b"PE\x00\x00" + struct.pack("<HHIIIHH", 0x014C, 0, 0, 0, 0, 224, chars)
    opt = struct.pack(
        "<HBB6I3I6H4I2H4I2I",
        0x010B, 0, 0,           # PE32 magic, linker versions
        0, 0, 0, 0, 0x1000, 0x1000,
        0x400000, 0x1000, 0x200,
        4, 0, 0, 0, 5, 0,
        0, 0x1000, 0x200, 0,    # win32ver, SizeOfImage, SizeOfHeaders, CheckSum
        2, 0,                   # GUI subsystem
        0x100000, 0x1000, 0x100000, 0x1000,
        0, 16,
    ) + b"\x00" * 128           # 16 empty data directories
    return (dos + coff + opt).ljust(0x200, b"\x00")


def _client_folder(parent, name, host=None, *, rof2=False, played=None):
    """An EverQuest folder as client_type sees one: its eqhost.txt, its build, its last session."""
    folder = parent / name
    folder.mkdir(parents=True)
    exe = bytearray(_pe_bytes())
    if rof2:
        exe[0x88:0x8C] = struct.pack("<I", 1368253839)  # TimeDateStamp, as read from a real RoF2
    (folder / "eqgame.exe").write_bytes(exe)
    if host is not None:
        (folder / "eqhost.txt").write_text(f"[LoginServer]\nHost={host}\n", encoding="utf-8")
    if played is not None:
        (folder / "Logs").mkdir()
        (folder / "Logs" / "dbg.txt").touch()
        os.utime(folder / "Logs" / "dbg.txt", (played, played))
    return folder


LIVE_HOST = "lvseq-live-l01.everquest.com:15900"
TEST_HOST = "lvseq-test-l01.everquest.com:15900"
EMU_HOST = "login.projecteq.net:5998"


class FakeRegistry:
    """Stands in for the two registry readers; `reads` lists the keys that were opened."""

    def __init__(self, monkeypatch):
        self.keys = {}
        self.reads = []
        monkeypatch.setattr(detecteq, "_reg_values", self._values)
        monkeypatch.setattr(detecteq, "_reg_subkeys", self._subkeys)

    def _values(self, hive, subkey, view=0):
        self.reads.append(subkey)
        return self.keys.get((hive, subkey), {})

    def _subkeys(self, hive, subkey, view=0):
        self.reads.append(subkey)
        prefix = subkey + "\\"
        return [key[len(prefix):] for h, key in self.keys if h == hive and key.startswith(prefix)]

    def ran(self, *folders, exe="eqgame.exe", suffix=".FriendlyAppName", key=detecteq._RUN_HISTORY_KEYS[0]):
        """Windows remembers running exe from each folder."""
        names = self.keys.setdefault(("HKEY_CURRENT_USER", key), {})
        names.update({f"{folder}{os.sep}{exe}{suffix}": "EverQuest" for folder in folders})

    def installed(self, folder, name="DGC-EverQuest"):
        self.keys[("HKEY_CURRENT_USER", rf"{detecteq._UNINSTALL_KEY}\{name}")] = {
            "DisplayIcon": f"{folder}{os.sep}Everquest.ico",
            "UninstallString": f"{folder}{os.sep}Uninstaller.exe",
        }


@pytest.fixture
def registry(monkeypatch):
    return FakeRegistry(monkeypatch)


def _install_macroquest(tmp_path, env="LIVE"):
    """Puts MacroQuest.exe where _install_settings' bundled settings look for it."""
    folder = tmp_path / "Downloads" / f"VanillaMQ_{env}"
    folder.mkdir(parents=True)
    (folder / "MacroQuest.exe").write_bytes(b"MZ")
    return folder


def _plan_with(*decisions):
    """A plan with one root resource per (action, reason) given."""
    actions = [
        PlannedAction(
            target_key=f"/{number}/", resource_id=str(number), root_resource_id=str(number),
            target_kind="root", action=action, reason=reason,
        )
        for number, (action, reason) in enumerate(decisions, start=1)
    ]
    return ExecutionPlan(actions={action.target_key: action for action in actions})
