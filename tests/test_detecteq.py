"""detecteq: which client a folder is for, and which folder a client's is."""

import os
import sys
from pathlib import Path

import pytest

from redfetch import config
from redfetch import detecteq
from redfetch.detecteq import Candidate

from conftest import (
    EMU_HOST,
    LIVE_HOST,
    TEST_HOST,
    _client_folder,
    _eq_folder,
    _install_settings,
)
from test_autologin_eqpath import _make_login_db

# The real ones, which conftest hides from every test.
USUAL_FOLDERS = detecteq._usual_folders
RUNNING_FOLDERS = detecteq._running_folders


def _mq_folder(tmp_path, env, eq_path):
    """An MQ folder whose AutoLogin has an EverQuest folder for env."""
    (tmp_path / "MQ" / "config").mkdir(parents=True)
    _make_login_db(str(tmp_path / "MQ" / "config" / "login.db"), [(env, str(eq_path))])
    return str(tmp_path / "MQ")


def _paths(candidates):
    return [candidate.path for candidate in candidates]


# --- client_type ---


@pytest.mark.parametrize(
    "host, rof2, client",
    [
        (LIVE_HOST, False, "LIVE"),
        (TEST_HOST, False, "TEST"),
        (EMU_HOST, False, "EMU"),
        ("127.0.0.1:5999", False, "EMU"),  # a local server
        ("everquest.com.example.net", False, "EMU"),  # not on everquest.com
        ("eqlplogin1.everquest.com:15900", False, detecteq.OLD_CLIENT),
        (None, False, None),
        ("", False, None),
        # RoF2's build settles it, whatever eqhost.txt says...
        (None, True, "EMU"),
        (LIVE_HOST, True, "EMU"),
        # ...but a copy that was never pointed at a server may be the user's clean one.
        ("eqlplogin1.everquest.com:15900", True, detecteq.OLD_CLIENT),
    ],
)
def test_client_type(tmp_path, host, rof2, client):
    folder = _client_folder(tmp_path, "EQ", host, rof2=rof2)
    assert detecteq.client_type(str(folder)) == client


def test_client_type_skips_a_commented_host(tmp_path):
    folder = _client_folder(tmp_path, "EQ")
    (folder / "eqhost.txt").write_text(f"[LoginServer]\n#Host={LIVE_HOST}\n; Host={LIVE_HOST}\n host = {TEST_HOST}\n")
    assert detecteq.client_type(str(folder)) == "TEST"


@pytest.mark.parametrize(
    "text",
    [
        f"[LoginServer]\nHost={LIVE_HOST}\nHost={TEST_HOST}\n",  # which one the game reads isn't ours to guess
        f"Host={LIVE_HOST}\n",
        "not an ini file",
    ],
)
def test_client_type_doesnt_guess_from_an_odd_eqhost(tmp_path, text):
    folder = _client_folder(tmp_path, "EQ")
    (folder / "eqhost.txt").write_text(text)
    assert detecteq.client_type(str(folder)) is None


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows ignores case")
def test_one_folder_spelled_two_ways_is_listed_once(tmp_path, registry):
    folder = _client_folder(tmp_path, "EQ", LIVE_HOST)
    registry.ran(folder, str(folder).upper())
    assert len(detecteq.find_candidates("LIVE", None)) == 1


def test_other_client_only_names_a_different_one(tmp_path):
    live = str(_client_folder(tmp_path, "live", LIVE_HOST))
    assert detecteq.other_client(live, "TEST") == "Live"
    assert detecteq.other_client(live, "LIVE") is None
    assert detecteq.other_client(str(_client_folder(tmp_path, "unknown")), "LIVE") is None


# --- resolve_eq_dir ---


def test_a_folder_near_everquest_is_everquest(tmp_path):
    folder = _eq_folder(tmp_path)
    (folder / "uifiles").mkdir()
    (tmp_path / "Other Game").mkdir()
    for picked in (folder, folder / "uifiles", folder / "eqgame.exe", tmp_path):
        assert detecteq.resolve_eq_dir(str(picked)) == str(folder), picked


def test_two_everquests_in_a_folder_arent_guessed_between(tmp_path):
    _eq_folder(tmp_path, "EverQuest")
    _eq_folder(tmp_path, "EverTest")
    assert detecteq.resolve_eq_dir(str(tmp_path)) is None


@pytest.mark.parametrize("path", ["", "{tmp}/missing/folder"])
def test_no_everquest_near_is_none(tmp_path, path):
    assert detecteq.resolve_eq_dir(path.format(tmp=tmp_path)) is None


# --- the registry ---


@pytest.mark.skipif(sys.platform != "win32", reason="needs a Windows registry")
def test_the_real_registry_is_read(monkeypatch):
    """Every other test fakes the two readers, and they turn any failure into "nothing found"."""
    import winreg

    monkeypatch.setattr(detecteq, "reg", winreg)
    windows = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion"
    for view in (0, 32, 64):
        assert "SystemRoot" in detecteq._reg_values("HKEY_LOCAL_MACHINE", windows, view)
        assert detecteq._reg_subkeys("HKEY_LOCAL_MACHINE", windows, view)
    assert detecteq._reg_values("HKEY_CURRENT_USER", r"Software\redfetch-no-such-key") == {}
    assert detecteq._reg_subkeys("HKEY_CURRENT_USER", r"Software\redfetch-no-such-key") == []


# --- find_candidates ---


def test_autologin_beats_run_history_which_isnt_read(tmp_path, registry):
    """Run history is personal, so it's only opened when nothing better has an answer."""
    mine = _client_folder(tmp_path, "mine", LIVE_HOST)
    registry.ran(_client_folder(tmp_path, "other", LIVE_HOST))

    found = detecteq.find_candidates("LIVE", _mq_folder(tmp_path, "live", mine))

    assert found == [Candidate(str(mine), detecteq.AUTOLOGIN, True)]
    assert registry.reads == []


def test_autologin_isnt_overruled_by_eqhost(tmp_path):
    """The user set that folder for this client, so it's sure without a matching host."""
    mine = _client_folder(tmp_path, "mine", TEST_HOST)
    found = detecteq.find_candidates("LIVE", _mq_folder(tmp_path, "live", mine))
    assert detecteq.settled(found).path == str(mine)


def test_run_history_beats_the_uninstall_keys(tmp_path, registry):
    played = _client_folder(tmp_path, "played", LIVE_HOST)
    registry.ran(played)
    registry.installed(_client_folder(tmp_path, "installed", LIVE_HOST))
    assert detecteq.find_candidates("LIVE", None) == [Candidate(str(played), detecteq.RUN_HISTORY, True)]


def test_another_clients_folder_doesnt_stop_the_walk(tmp_path, registry):
    registry.ran(_client_folder(tmp_path, "live", LIVE_HOST))
    registry.installed(_client_folder(tmp_path, "test", TEST_HOST), name="DGC-EverQuest (2)")
    assert detecteq.find_candidates("TEST", None) == [Candidate(str(tmp_path / "test"), detecteq.INSTALLED, True)]


@pytest.mark.parametrize(
    "name, seen",
    [
        ("DGC-EverQuest", True),
        ("Steam App 205710", True),
        ("Steam App 2057100", False),
        ("7-Zip", False),
    ],
)
def test_only_everquests_uninstall_keys_count(tmp_path, registry, name, seen):
    registry.installed(_client_folder(tmp_path, "live", LIVE_HOST), name=name)
    assert bool(detecteq.find_candidates("LIVE", None)) is seen


@pytest.mark.parametrize(
    "variable, place",
    [
        ("PUBLIC", "Daybreak Game Company/Installed Games"),
        ("PUBLIC", "Sony Online Entertainment/Installed Games"),
        ("ProgramFiles(x86)", "Steam/steamapps/common"),
    ],
)
def test_the_usual_folders_come_last(tmp_path, registry, monkeypatch, variable, place):
    monkeypatch.setattr(detecteq, "_usual_folders", USUAL_FOLDERS)
    for name in ("PUBLIC", "ProgramFiles(x86)"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(variable, str(tmp_path))
    usual = _client_folder(tmp_path / place, "EverQuest", LIVE_HOST)
    assert detecteq.find_candidates("LIVE", None) == [Candidate(str(usual), detecteq.USUAL_PLACE, True)]

    registry.installed(_client_folder(tmp_path, "installed", LIVE_HOST))
    assert _paths(detecteq.find_candidates("LIVE", None)) == [str(tmp_path / "installed")]


@pytest.mark.parametrize(
    "key, suffix",
    [
        (r"Software\Classes\Local Settings\Software\Microsoft\Windows\Shell\MuiCache", ".FriendlyAppName"),
        (r"Software\Microsoft\Windows NT\CurrentVersion\AppCompatFlags\Layers", ""),
        (r"Software\Microsoft\Windows NT\CurrentVersion\AppCompatFlags\Compatibility Assistant\Store", ""),
    ],
)
def test_each_run_history_key_is_read(tmp_path, registry, key, suffix):
    """Spelled out: a typo in one would only show up as a folder nobody finds."""
    folder = _client_folder(tmp_path, "EQ", LIVE_HOST)
    registry.ran(folder, key=key, suffix=suffix)
    assert _paths(detecteq.find_candidates("LIVE", None)) == [str(folder)]


@pytest.mark.parametrize(
    "value",
    [
        "{folder}",
        '"{folder}"',
        "{folder}/eqgame.exe,0",
        '"{folder}/Uninstaller.exe" /S',
        "{folder}/Uninstaller.exe",
    ],
)
def test_an_install_for_everyone_is_found_however_its_written(tmp_path, registry, value):
    """HKLM holds installs made for every user; the folder can come from any of three values."""
    folder = _client_folder(tmp_path, "Ever Quest", LIVE_HOST)
    registry.keys[("HKEY_LOCAL_MACHINE", rf"{detecteq._UNINSTALL_KEY}\DGC-EverQuest")] = {
        "InstallLocation": value.format(folder=folder)
    }
    assert _paths(detecteq.find_candidates("LIVE", None)) == [str(folder)]


def test_a_folder_known_only_by_launchpad_is_found(tmp_path, registry):
    """The only trace the owner's Test folder left in run history."""
    folder = _client_folder(tmp_path, "EverTest", TEST_HOST)
    registry.ran(folder, exe="LaunchPad.exe", suffix=".ApplicationCompany")
    assert _paths(detecteq.find_candidates("TEST", None)) == [str(folder)]


def test_run_history_keeps_only_everquest(tmp_path, registry):
    """Other programs, deleted folders and repeats are dropped."""
    folder = _client_folder(tmp_path, "EQ", LIVE_HOST)
    registry.ran(folder, tmp_path / "deleted")
    registry.ran(folder, exe="LaunchPad.exe")
    registry.ran(_client_folder(tmp_path, "lookalike", LIVE_HOST), exe="myeqgame.exe")
    registry.ran(_client_folder(tmp_path, "secret", LIVE_HOST), exe="notepad.exe")
    assert detecteq.settled(detecteq.find_candidates("LIVE", None)).path == str(folder)


def test_the_most_recently_played_wins(tmp_path, registry):
    registry.ran(
        _client_folder(tmp_path, "older", LIVE_HOST, played=1_000),
        _client_folder(tmp_path, "newer", LIVE_HOST, played=2_000),
        _client_folder(tmp_path, "unplayed", LIVE_HOST),
    )
    assert _paths(detecteq.find_candidates("LIVE", None)) == [str(tmp_path / "newer")]


@pytest.mark.parametrize("played", [None, 1_000])
def test_a_tie_isnt_settled(tmp_path, registry, played):
    both = [_client_folder(tmp_path, name, LIVE_HOST, played=played) for name in ("a", "b")]
    registry.ran(*both)
    found = detecteq.find_candidates("LIVE", None)
    assert _paths(found) == [str(folder) for folder in both]
    assert detecteq.settled(found) is None


def test_an_unknown_folder_is_unsure_and_the_walk_goes_on(tmp_path, registry):
    unknown = _client_folder(tmp_path, "unknown")
    registry.ran(unknown)
    found = detecteq.find_candidates("LIVE", None)
    assert found == [Candidate(str(unknown), detecteq.RUN_HISTORY, False)]
    assert detecteq.settled(found) is None

    registry.installed(_client_folder(tmp_path, "sure", LIVE_HOST))
    assert _paths(detecteq.find_candidates("LIVE", None)) == [str(tmp_path / "sure")]


def test_an_old_client_is_nobodys(tmp_path, registry):
    registry.ran(_client_folder(tmp_path, "clean", "eqlplogin1.everquest.com:15900", rof2=True))
    for env in config.ENVS:
        assert detecteq.find_candidates(env, None) == []


def test_taken_and_declined_folders_are_dropped(tmp_path, registry):
    folder = _client_folder(tmp_path, "EQ", LIVE_HOST)
    registry.ran(folder)
    assert detecteq.find_candidates("LIVE", None, taken=[str(folder / "inside")]) == []
    assert detecteq.find_candidates("LIVE", None, declined=[str(folder)]) == []


# --- going by the settings ---


def _settings(tmp_path, monkeypatch, toml, env="EMU"):
    _install_settings(tmp_path, monkeypatch, local_toml=toml, env=env)


def test_a_folder_in_use_elsewhere_isnt_offered(tmp_path, registry, monkeypatch):
    names = ("free", "live", "server", "source")
    folders = {name: _client_folder(tmp_path, name, EMU_HOST) for name in names}
    registry.ran(*folders.values())
    _settings(
        tmp_path,
        monkeypatch,
        (
            f"[LIVE]\nEQPATH = '{folders['live']}'\n"
            f"[EMU]\nCLEAN_SOURCE = '{folders['source']}'\n"
            f"[EMU.SERVERS.takp]\nopt_in = true\neqpath = '{folders['server']}'\n"
        ),
    )
    assert _paths(detecteq.search("EMU")) == [str(folders["free"])]


def test_a_clean_zip_inside_a_folder_doesnt_take_it(tmp_path, registry, monkeypatch):
    folder = _client_folder(tmp_path, "EQ", EMU_HOST)
    (folder / "rof2.zip").touch()
    registry.ran(folder)
    _settings(tmp_path, monkeypatch, f"[EMU]\nCLEAN_SOURCE = '{folder / 'rof2.zip'}'\n")
    assert _paths(detecteq.search("EMU")) == [str(folder)]


def test_search_leaves_a_client_that_has_a_folder_alone(tmp_path, registry, monkeypatch):
    registry.ran(_client_folder(tmp_path, "found", LIVE_HOST))
    _settings(tmp_path, monkeypatch, f"[LIVE]\nEQPATH = '{_eq_folder(tmp_path)}'\n", env="LIVE")
    assert detecteq.search("LIVE") == []
    assert registry.reads == []


def test_search_leaves_a_named_server_alone(tmp_path, registry, monkeypatch):
    registry.ran(_client_folder(tmp_path, "found", EMU_HOST))
    _settings(tmp_path, monkeypatch, "[EMU]\nACTIVE_SERVER = 'takp'\n[EMU.SERVERS.takp]\nopt_in = true\n")
    assert detecteq.search("EMU") == []


def test_a_declined_folder_only_comes_back_for_detect(tmp_path, registry, monkeypatch):
    first, second = (_client_folder(tmp_path, name) for name in ("first", "second"))
    registry.ran(first)
    _settings(tmp_path, monkeypatch, "", env="LIVE")

    detecteq.decline("LIVE", detecteq.search("LIVE"))
    assert detecteq.search("LIVE") == []
    assert _paths(detecteq.search("TEST")) == [str(first)]  # the "no" was about Live

    registry.ran(second)  # a later "no" keeps the earlier one
    detecteq.decline("LIVE", detecteq.search("LIVE"))
    assert detecteq.search("LIVE") == []

    assert _paths(detecteq.detect("LIVE")) == [str(first), str(second)]


def test_detect_lists_every_source_with_the_running_game_first(tmp_path, registry, monkeypatch):
    """It can replace a wrong folder, so a match doesn't stop it. A running EverQuest is listed
    even when it looks like another client's, so "start it, then press Detect" always works."""
    current = _client_folder(tmp_path, "current", LIVE_HOST)
    ran = _client_folder(tmp_path, "ran", LIVE_HOST)
    installed = _client_folder(tmp_path, "installed", LIVE_HOST)
    running = _client_folder(tmp_path, "running", TEST_HOST)
    registry.ran(current, ran)
    registry.installed(installed)
    monkeypatch.setattr(detecteq, "_running_folders", RUNNING_FOLDERS)
    monkeypatch.setattr(
        detecteq.processes,
        "running_executable_paths",
        lambda: {
            os.path.normcase(running / "eqgame.exe"),
            os.path.normcase(_client_folder(tmp_path, "other", LIVE_HOST) / "other.exe"),
        },
    )
    _settings(tmp_path, monkeypatch, f"[LIVE]\nEQPATH = '{current}'\n", env="LIVE")

    assert detecteq.detect("LIVE") == [
        Candidate(str(Path(running).resolve()), detecteq.RUNNING, False),
        Candidate(str(ran), detecteq.RUN_HISTORY, True),
        Candidate(str(installed), detecteq.INSTALLED, True),
    ]


def test_detect_can_replace_a_named_servers_folder(tmp_path, registry, monkeypatch):
    wrong, right = (_client_folder(tmp_path, name, EMU_HOST) for name in ("wrong", "right"))
    registry.ran(wrong, right)
    toml = f"[EMU]\nACTIVE_SERVER = 'takp'\nEQPATH = '{wrong}'\n[EMU.SERVERS.takp]\nopt_in = true\neqpath = '{wrong}'\n"
    _settings(tmp_path, monkeypatch, toml)
    assert _paths(detecteq.detect("EMU")) == [str(right)]
