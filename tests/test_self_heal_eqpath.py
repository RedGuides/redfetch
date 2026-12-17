"""config.self_heal_eqpath fills a blank/stale EQPATH from MacroQuest autologin at startup."""
import os
import sqlite3
from contextlib import closing

import pytest

from redfetch import config
from redfetch import detecteq

from conftest import EMU_HOST, LIVE_HOST, TEST_HOST, _client_folder, _install_settings


# --- login.db / folder fixtures ---------------------------------------------

def _make_login_db(config_dir, rows):
    """A minimal login.db with just the server_types table MQ reads the EQ path from."""
    with closing(sqlite3.connect(str(config_dir / "login.db"))) as con:
        con.execute("CREATE TABLE server_types (type text primary key, eq_path text not null)")
        con.executemany("INSERT INTO server_types (type, eq_path) VALUES (LOWER(?), ?)", rows)
        con.commit()


def _make_vvmq(tmp_path, name, server_type, eq_path):
    """A VVMQ folder whose config/login.db maps `server_type` -> `eq_path`."""
    vvmq = tmp_path / name
    (vvmq / "config").mkdir(parents=True)
    _make_login_db(vvmq / "config", [(server_type, str(eq_path))])
    return vvmq


@pytest.fixture
def eq_dir(tmp_path):
    """A valid EverQuest folder (passes detecteq.is_valid_eq_dir)."""
    d = tmp_path / "EverQuest"
    d.mkdir()
    (d / "eqgame.exe").touch()
    return d


# --- fake settings + update_setting spy -------------------------------------

# config.VANILLA_MAP: LIVE -> 1974, TEST -> 2218, EMU -> 60
_VVMQ_ID = {"LIVE": "1974", "TEST": "2218", "EMU": "60"}


class _FakeEnv:
    def __init__(self, eqpath=None, special_resources=None, download_folder="", active_server=None):
        self._eqpath = eqpath
        self._active_server = active_server
        self.SPECIAL_RESOURCES = special_resources or {}
        self.DOWNLOAD_FOLDER = download_folder

    def get(self, key, default=None):
        if key == "EQPATH":
            return self._eqpath
        if key == "ACTIVE_SERVER":
            return self._active_server
        return default


class _FakeSettings:
    def __init__(self, envs, raise_on=()):
        self._envs = envs
        self._raise_on = set(raise_on)
        self.ENV = "LIVE"

    def from_env(self, env):
        if env in self._raise_on:
            raise RuntimeError(f"boom for {env}")
        return self._envs[env]  # KeyError for unconfigured envs -> heal's except skips it


def _env_with_vvmq(env, vvmq, eqpath=None, active_server=None):
    """A fake env whose VVMQ special resource points at `vvmq` via custom_path."""
    return _FakeEnv(
        eqpath=eqpath,
        active_server=active_server,
        special_resources={_VVMQ_ID[env]: {"custom_path": str(vvmq)}},
    )


@pytest.fixture
def spy(monkeypatch):
    """Record update_setting calls instead of touching disk; returns the call list."""
    calls = []
    monkeypatch.setattr(
        config, "update_setting",
        lambda path, value, env=None: calls.append((path, value, env)),
    )
    return calls


def _install(monkeypatch, envs, raise_on=()):
    monkeypatch.setattr(config, "settings", _FakeSettings(envs, raise_on))


def _healed(eq_dir, env):
    """The (args) tuple update_setting should receive for a heal of `env`."""
    return (["EQPATH"], os.path.normpath(str(eq_dir)), env)


# --- heal policy ------------------------------------------------------------

def test_blank_eqpath_heals_from_autologin(tmp_path, eq_dir, spy, monkeypatch):
    vvmq = _make_vvmq(tmp_path, "vvmq_live", "live", eq_dir)
    _install(monkeypatch, {"LIVE": _env_with_vvmq("LIVE", vvmq, eqpath=None)})

    config.self_heal_eqpath()

    assert spy == [_healed(eq_dir, "LIVE")]


def test_stale_eqpath_is_reheal(tmp_path, eq_dir, spy, monkeypatch):
    # stored path's folder is gone -> the empty-or-invalid middle ground re-heals it
    vvmq = _make_vvmq(tmp_path, "vvmq_live", "live", eq_dir)
    stale = str(tmp_path / "gone")
    _install(monkeypatch, {"LIVE": _env_with_vvmq("LIVE", vvmq, eqpath=stale)})

    config.self_heal_eqpath()

    assert spy == [_healed(eq_dir, "LIVE")]


def test_valid_stored_eqpath_never_clobbered(tmp_path, eq_dir, spy, monkeypatch):
    other = tmp_path / "OtherEQ"
    other.mkdir()
    (other / "eqgame.exe").touch()
    vvmq = _make_vvmq(tmp_path, "vvmq_live", "live", eq_dir)  # autologin knows a different valid dir
    _install(monkeypatch, {"LIVE": _env_with_vvmq("LIVE", vvmq, eqpath=str(other))})

    config.self_heal_eqpath()

    assert spy == []  # a valid deliberate value wins; no probe, no write


def test_no_login_db_no_heal(tmp_path, spy, monkeypatch):
    vvmq = tmp_path / "vvmq_live"
    (vvmq / "config").mkdir(parents=True)  # MQ folder exists but autologin never ran
    _install(monkeypatch, {"LIVE": _env_with_vvmq("LIVE", vvmq, eqpath=None)})

    config.self_heal_eqpath()

    assert spy == []


def test_exception_in_one_env_does_not_abort_others(tmp_path, eq_dir, spy, monkeypatch):
    vvmq_test = _make_vvmq(tmp_path, "vvmq_test", "test", eq_dir)
    # LIVE blows up on access; the later TEST env must still heal (isolation)
    _install(
        monkeypatch,
        {"TEST": _env_with_vvmq("TEST", vvmq_test, eqpath=None)},
        raise_on={"LIVE"},
    )

    config.self_heal_eqpath()

    assert spy == [_healed(eq_dir, "TEST")]


# --- the multipath heal gate (emu-multipath guard 4) -------------------------

def test_active_server_gates_emu_heal(tmp_path, eq_dir, spy, monkeypatch):
    """With a server active, EMU's path belongs to switch_server. login.db holds
    exactly one emu path — "healing" could cross-wire another server's dir, so a
    broken path must surface in the UI instead."""
    vvmq = _make_vvmq(tmp_path, "vvmq_emu", "emu", eq_dir)
    broken = str(tmp_path / "gone")
    _install(
        monkeypatch,
        {"EMU": _env_with_vvmq("EMU", vvmq, eqpath=broken, active_server="lazarus")},
    )

    config.self_heal_eqpath()

    assert spy == []


def test_emu_without_active_server_still_heals(tmp_path, eq_dir, spy, monkeypatch):
    """Regression: the gate only fires on ACTIVE_SERVER, not on the EMU env itself."""
    vvmq = _make_vvmq(tmp_path, "vvmq_emu", "emu", eq_dir)
    _install(monkeypatch, {"EMU": _env_with_vvmq("EMU", vvmq, eqpath=None)})

    config.self_heal_eqpath()

    assert spy == [_healed(eq_dir, "EMU")]


def test_live_and_test_heal_regardless_of_emu_active_server(tmp_path, eq_dir, spy, monkeypatch):
    vvmq_live = _make_vvmq(tmp_path, "vvmq_live", "live", eq_dir)
    vvmq_test = _make_vvmq(tmp_path, "vvmq_test", "test", eq_dir)
    vvmq_emu = _make_vvmq(tmp_path, "vvmq_emu", "emu", eq_dir)
    _install(
        monkeypatch,
        {
            "LIVE": _env_with_vvmq("LIVE", vvmq_live, eqpath=None),
            "TEST": _env_with_vvmq("TEST", vvmq_test, eqpath=None),
            "EMU": _env_with_vvmq("EMU", vvmq_emu, eqpath=None, active_server="lazarus"),
        },
    )

    config.self_heal_eqpath()

    assert spy == [_healed(eq_dir, "LIVE"), _healed(eq_dir, "TEST")]


# --- without login.db: the rest of the PC, for the active client --------------

def _eqpaths():
    return {env: config.settings.from_env(env).get("EQPATH") for env in config.ENVS}


def test_one_sure_match_fills_and_says_where_from(tmp_path, registry, monkeypatch, capsys):
    folder = _client_folder(tmp_path, "EQ", LIVE_HOST)
    registry.ran(folder)
    _install_settings(tmp_path, monkeypatch, env="LIVE")

    config.self_heal_eqpath()

    assert _eqpaths()["LIVE"] == str(folder)
    assert f"Live EverQuest folder: {folder} (Windows run history)" in capsys.readouterr().out


def test_only_the_active_client_is_searched_for(tmp_path, registry, monkeypatch):
    """Most people use one client, so the others stay blank and would cost a search every start."""
    registry.ran(_client_folder(tmp_path, "test", TEST_HOST), _client_folder(tmp_path, "emu", EMU_HOST))
    _install_settings(tmp_path, monkeypatch, env="EMU")

    config.self_heal_eqpath()

    assert _eqpaths() == {"LIVE": "", "TEST": "", "EMU": str(tmp_path / "emu")}


def test_login_db_still_wins(tmp_path, eq_dir, registry, monkeypatch):
    registry.ran(_client_folder(tmp_path, "history", LIVE_HOST))
    vvmq = _make_vvmq(tmp_path, "vvmq_live", "live", eq_dir)
    _install_settings(tmp_path, monkeypatch, env="LIVE",
                      local_toml=f"[LIVE.SPECIAL_RESOURCES.1974]\ncustom_path = '{vvmq}'\n")

    config.self_heal_eqpath()

    assert _eqpaths()["LIVE"] == str(eq_dir)


@pytest.mark.parametrize("played, filled", [((1_000, 2_000), "b"), ((None, None), None)])
def test_two_matches_fill_only_when_one_was_played_last(tmp_path, registry, monkeypatch, played, filled):
    registry.ran(*(
        _client_folder(tmp_path, name, LIVE_HOST, played=when) for name, when in zip("ab", played)
    ))
    _install_settings(tmp_path, monkeypatch, env="LIVE")

    config.self_heal_eqpath()

    assert _eqpaths()["LIVE"] == (str(tmp_path / filled) if filled else "")


def test_an_unsure_or_declined_match_isnt_filled(tmp_path, registry, monkeypatch):
    declined = _client_folder(tmp_path, "declined", LIVE_HOST)
    registry.ran(declined, _client_folder(tmp_path, "unknown"))
    _install_settings(tmp_path, monkeypatch, env="LIVE",
                      local_toml=f"[LIVE]\n{detecteq.DECLINED_KEY} = ['{declined}']\n")

    config.self_heal_eqpath()

    assert _eqpaths()["LIVE"] == ""


def test_a_missing_folder_is_asked_about_not_replaced(tmp_path, registry, monkeypatch):
    """It may be on an unplugged drive. Another install found on the PC used to take its place
    for good, so UIs and maps kept going there after the drive was back."""
    other = _client_folder(tmp_path, "other", LIVE_HOST)
    registry.ran(other)
    unplugged = str(tmp_path / "unplugged" / "EverQuest")
    _install_settings(tmp_path, monkeypatch, env="LIVE", local_toml=f"[LIVE]\nEQPATH = '{unplugged}'\n")

    config.self_heal_eqpath()

    assert _eqpaths()["LIVE"] == unplugged
    assert [candidate.path for candidate in detecteq.search("LIVE")] == [str(other)]  # what gets offered


def test_a_client_picked_for_one_run_is_searched_for_too(tmp_path, registry, monkeypatch):
    """`--client` comes after startup's search, which only covered the saved client."""
    from redfetch.main import Env, _apply_client_override

    registry.ran(_client_folder(tmp_path, "test", TEST_HOST))
    _install_settings(tmp_path, monkeypatch, env="LIVE")
    monkeypatch.setattr(config, "select_environment_in_memory",
                        lambda env: setattr(config.settings, "ENV", env))

    _apply_client_override(Env.TEST)

    assert _eqpaths()["TEST"] == str(tmp_path / "test")


# --- the @format linchpin ---------------------------------------------------

def test_maps_resolve_under_stored_eqpath(tmp_path, monkeypatch):
    """A stored EQPATH (where the heal writes it) makes maps resource 153 resolve to <eq>/maps."""
    from dynaconf import Dynaconf
    from redfetch import sync_discovery

    monkeypatch.setenv("REDFETCH_DATA_DIR", str(tmp_path))
    eq = tmp_path / "EverQuest"
    eq.mkdir()

    # The heal lands EQPATH in settings.local.toml; write it there and read it back like production.
    local = tmp_path / "settings.local.toml"
    local.write_text(f'[LIVE]\nEQPATH = "{eq.as_posix()}"\n', encoding="utf-8")

    real = Dynaconf(
        settings_files=[os.path.join(config.script_dir, "settings.toml"), str(local)],
        environments=True,
        merge_enabled=True,
        env_switcher="REDFETCH_ENV",
    )
    real.ENV = "LIVE"
    monkeypatch.setattr(config, "settings", real)

    resolved = sync_discovery.resolve_root_path("153", None, "LIVE")
    assert resolved == os.path.normpath(str(eq / "maps"))

