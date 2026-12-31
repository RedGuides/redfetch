"""Helpers shared across the test suite."""

import asyncio
import os
import socket
import sys
import time
from functools import partial

import httpx
import pefile
import pytest
from dynaconf import Dynaconf
from rich.text import Text
from tenacity import wait_none
from textual import events
from textual.widgets import Button, Digits, Tab

import preview
from redfetch import auth
from redfetch import config
from redfetch import detecteq
from redfetch import download
from redfetch import laa
from redfetch import main
from redfetch import net
from redfetch import runtime_errors
from redfetch import tui
from redfetch import tui_modals
from redfetch.sync_types import ExecutionPlan, PlannedAction, SyncOutcome


def flat_output(result):
    """CLI output as plain text: ANSI styling stripped, rich's box wrapping collapsed."""
    return " ".join(Text.from_ansi(result.output).plain.replace("│", " ").split())


def _install_settings(tmp_path, monkeypatch, local_toml="", bundle_toml=None, env="EMU", current_env=None):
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


@pytest.fixture(autouse=True)
def disable_double_click_guard(monkeypatch):
    """Let tests dismiss dialogs immediately."""
    monkeypatch.setattr(tui_modals.QuestionScreen, "DOUBLE_CLICK_GUARD_SECONDS", 0)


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


def _header(layout, **fields):
    """One PE header as bytes: zeros apart from the fields named."""
    header = pefile.Structure(layout)
    header.__unpack__(bytes(header.sizeof()))
    for name, value in fields.items():
        setattr(header, name, value)
    return header.__pack__()


def _pe_bytes(*, laa_on=False, built=0):
    """A minimal 32-bit PE that pefile can parse."""
    chars = 0x0102 | (0x0020 if laa_on else 0)
    dos = _header(pefile.PE.__IMAGE_DOS_HEADER_format__, e_magic=pefile.IMAGE_DOS_SIGNATURE, e_lfanew=0x80)
    signature = _header(pefile.PE.__IMAGE_NT_HEADERS_format__, Signature=pefile.IMAGE_NT_SIGNATURE)
    coff = _header(
        pefile.PE.__IMAGE_FILE_HEADER_format__, TimeDateStamp=built, SizeOfOptionalHeader=224, Characteristics=chars
    )
    opt = _header(pefile.PE.__IMAGE_OPTIONAL_HEADER_format__, Magic=pefile.OPTIONAL_HEADER_MAGIC_PE)
    return (dos.ljust(0x80, b"\x00") + signature + coff + opt).ljust(0x200, b"\x00")


def _eq(tmp_path, body=None):
    """A folder whose eqgame.exe is a real (synthetic) PE, flag off by default."""
    folder = tmp_path / "EQ"
    folder.mkdir()
    (folder / laa.EQGAME_EXE).write_bytes(_pe_bytes() if body is None else body)
    return folder


def _client_folder(parent, name, host=None, *, rof2=False, played=None):
    """An EverQuest folder as client_type sees one: its eqhost.txt, its build, its last session."""
    folder = parent / name
    folder.mkdir(parents=True)
    built = 1368253839 if rof2 else 0  # as read from a real RoF2
    (folder / "eqgame.exe").write_bytes(_pe_bytes(built=built))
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
        return [key[len(prefix) :] for h, key in self.keys if h == hive and key.startswith(prefix)]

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


@pytest.fixture(autouse=True)
def no_retry_waits(monkeypatch):
    """Skip HTTP retry delays without changing the number of attempts."""
    for retried in (net.get_json, download.download_file_async):
        monkeypatch.setattr(retried.retry, "wait", wait_none())


@pytest.fixture
def no_connection(monkeypatch):
    """Simulate a Windows DNS failure."""

    def lookup(*args, **kwargs):
        raise socket.gaierror(11002, "getaddrinfo failed")

    monkeypatch.setattr(socket, "getaddrinfo", lookup)


@pytest.fixture
def login_to_renew(monkeypatch):
    """Supply an expired access token and fail on browser login."""
    monkeypatch.delenv("REDGUIDES_API_KEY", raising=False)
    monkeypatch.setattr(auth, "_get_setting", lambda name, default=None: "id" if name == "OAUTH_CLIENT_ID" else default)
    monkeypatch.setattr(auth, "get_cached_tokens", lambda: {"access_token": "old", "refresh_token": "kept"})
    monkeypatch.setattr(auth, "token_is_valid", lambda: False)
    monkeypatch.setattr(auth.keyring, "get_password", lambda service, name: "kept")
    monkeypatch.setattr(auth, "first_authorization", lambda *a, **k: pytest.fail("opened the browser"))


@pytest.fixture
def redguides_failing(monkeypatch):
    """Return HTTP 503 on token refresh."""
    request = httpx.Request("POST", auth.TOKEN_ENDPOINT)
    monkeypatch.setattr(httpx, "post", lambda *a, **k: httpx.Response(503, request=request))


def _redfetch(monkeypatch, *args):
    """Run the CLI and return its exit code."""
    monkeypatch.setattr(sys, "argv", ["redfetch", *args])
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)  # Undo Typer's override after the test.
    monkeypatch.setattr(main, "_reconfigure_console_streams", lambda: None)
    monkeypatch.setattr(main.utils, "ensure_cooked_console", lambda: None)
    with pytest.raises(SystemExit) as stopped:
        main.main()
    return stopped.value.code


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
            target_key=f"/{number}/",
            resource_id=str(number),
            root_resource_id=str(number),
            target_kind="root",
            action=action,
            reason=reason,
        )
        for number, (action, reason) in enumerate(decisions, start=1)
    ]
    return ExecutionPlan(actions={action.target_key: action for action in actions})


# --- the TUI, mounted ---------------------------------------------------------

SIZE = (130, 55)
QUIET = 0.05  # seconds without a message before the app has settled. Textual sits on a resize for 0.008.
BLOCKED, DOWNLOAD = ("block", "needs_level_2"), ("download", "not_installed")
UPDATED = SyncOutcome(success=True, execution_plan=_plan_with(DOWNLOAD))  # a run that installed something


@pytest.fixture
def app(tmp_path, monkeypatch):
    """The real app on RoF2 with one custom server, and nothing that leaves this computer."""
    folder = _eq(tmp_path)
    _install_settings(
        tmp_path,
        monkeypatch,
        current_env="EMU",
        local_toml=(
            f"[DEFAULT]\nDOWNLOAD_FOLDER = '{tmp_path}'\n"
            f"[EMU]\nEQPATH = '{folder}'\n"
            f"[EMU.SERVERS.takp]\nlabel = 'PEQ [TAKP]'\nopt_in = true\neqpath = '{folder}'\n"
        ),
    )
    monkeypatch.setattr(config, "write_env_to_file", lambda env: None)
    monkeypatch.setattr(tui.utils, "dx9_notice_wanted", lambda: False)
    monkeypatch.setattr(tui.utils, "in_old_console", lambda: False)
    monkeypatch.setattr(tui.Redfetch, "load_startup_status", lambda self: None)
    for (module, name), fake in preview.fakes(step=0).items():
        monkeypatch.setattr(module, name, fake)

    app = tui.Redfetch()
    app.animation_level = "none"
    app.toasts = []
    notify = app.notify

    def record(message, **kwargs):
        app.toasts.append(str(message))
        notify(message, **kwargs)

    app.notify = record
    _listen(app)
    return app


def _listen(app):
    """Have the app note when it last handled a message, so _settle can tell when it has gone quiet."""

    def hear(message):
        # The pilot's own callbacks and a timer's ticks aren't the app reacting.
        if not isinstance(message, (events.Callback, events.Timer)):
            app.heard = time.perf_counter()

    app.run_test = partial(app.run_test, message_hook=hear)


async def _until(pilot, condition):
    """Wait until condition() holds; fail the test if it never does."""
    for _ in range(200):
        if condition():
            return
        await pilot.pause(0.02)
    pytest.fail("timed out waiting for the app")


async def _settle(pilot):
    """Pause until the app has stopped reacting, e.g. to a resize or a change of tab."""
    # One pause can end while Textual is still rebuilding a widget, mostly on Windows.
    pilot.app.heard = time.perf_counter()
    quiet = 0
    for _ in range(200):
        await pilot.pause(0.02)
        # Twice in a row: a pause ends with a layout, and what that sets off is only heard in the next one.
        quiet = quiet + 1 if time.perf_counter() - pilot.app.heard > QUIET else 0
        if quiet == 2:
            return
    pytest.fail("the app never went quiet")


def _text(app, widget):
    return str(app.query_one(widget).render())


def _card(app):
    """The Fetch card's sentence, muted line, percentage and button label."""
    button = app.query_one("#update_watched", Button)
    digits = app.query_one("#fetch_digits", Digits)
    sentence = _text(app, "#fetch_sentence")
    if digits.display:  # a window with room draws the count big, above the sentence
        sentence = f"{digits.value} {sentence}"
    return (sentence, _text(app, "#fetch_detail"), _text(app, "#fetch_percent"), button.label.plain)


def _tabs(app):
    return "|".join(tab.label_text for tab in app.query(Tab) if not tab.has_class("-hidden"))


def _sync_returns(monkeypatch, outcome):
    """Replace the sync; it finishes when the returned event is set."""
    finish = asyncio.Event()

    async def run(self, resource_ids=None):
        self._show_sync_progress(("total", 2, None))
        self._show_sync_progress(("done", "1", "downloaded"))
        await finish.wait()
        return outcome

    monkeypatch.setattr(tui.Redfetch, "run_synchronization", run)
    return finish


async def _press(pilot, app, button):
    """Press a button of the Servers tab as a click does, which takes the focus there first.
    The mouse stays where it was, so nothing is drawn as pointed at."""
    button = app.query_one(button, Button)
    button.focus()
    await pilot.pause()
    button.press()
    await pilot.pause()


def _hint(app, tab):
    """The line over the footer, on the tabs that have one."""
    return _text(app, f"#{tab}_scroll HintLine")
