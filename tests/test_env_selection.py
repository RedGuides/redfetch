"""Tests for environment selection via --client."""
import json
from types import SimpleNamespace

import pytest
import typer

from redfetch.main import Env, _apply_client_override
from redfetch import config, main, update_status


@pytest.fixture
def fake_config(monkeypatch):
    """Patch config.settings with a fake, capture ephemeral selections, fail on any persist."""
    fake = SimpleNamespace(ENV="LIVE")
    monkeypatch.setattr(config, "settings", fake)
    selected = []

    def fake_select(new_env):
        fake.ENV = new_env
        selected.append(new_env)

    monkeypatch.setattr(config, "select_environment_in_memory", fake_select)
    monkeypatch.setattr(
        config, "switch_environment",
        lambda *a, **k: pytest.fail("--client must not persist the environment"),
    )
    return fake, selected


def test_server_flag_selects_environment_in_memory(fake_config):
    """--client EMU while on LIVE selects EMU for this run only, without persisting."""
    settings, selected = fake_config
    _apply_client_override(client=Env.EMU)
    assert selected == ["EMU"]
    assert settings.ENV == "EMU"


def test_server_flag_noop_when_omitted(fake_config):
    """No --client at all must leave the environment untouched."""
    settings, selected = fake_config
    _apply_client_override(client=None)
    assert selected == []
    assert settings.ENV == "LIVE"


def test_saving_a_setting_keeps_the_client_picked_for_this_run(tmp_path, monkeypatch):
    """A save reloads the settings, and the reload reads the saved client back from .env. So
    anything saved during `update --client TEST`, such as a found EverQuest folder, sent the
    rest of the run to Live. Needs the real initialize_config: the .env is what does it."""
    for name in ("settings", "config_dir", "env_file_path"):
        monkeypatch.setattr(config, name, None)
    # initialize_config sets these for the whole process; setenv puts them back afterwards.
    for name in ("REDFETCH_ENV", "REDFETCH_CONFIG_DIR", "REDFETCH_DATA_DIR"):
        monkeypatch.setenv(name, "")
    monkeypatch.setattr(config, "DEFAULT_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(config, "user_data_dir", lambda *args: str(tmp_path))  # Linux keeps data apart
    monkeypatch.setattr("redfetch.config_firstrun.first_run_setup", lambda: str(tmp_path))
    (tmp_path / ".env").write_text("REDFETCH_ENV=LIVE\n", encoding="utf-8")
    config.initialize_config()
    assert config.settings.ENV == "LIVE"

    _apply_client_override(client=Env.TEST)
    (tmp_path / "Downloads").rmdir()
    config.update_setting(["AUTO_UPDATE"], False)

    # Putting the client back used to recheck every setting, which recreates this folder, or
    # fails a save that had already been written when it can't.
    assert not (tmp_path / "Downloads").exists()
    assert config.settings.ENV == "TEST"
    assert config.active_settings().get("THEME") == "gruvbox"  # Test's own
    assert config.settings.from_env("TEST").get("AUTO_UPDATE") is False
    assert "REDFETCH_ENV=LIVE" in (tmp_path / ".env").read_text(encoding="utf-8")


def _read_status(tmp_path):
    return json.loads(
        (tmp_path / update_status.UPDATE_STATUS_FILENAME).read_text(encoding="utf-8")
    )


def _fake_settings(env="LIVE"):
    """A minimal stand-in for config.settings that supports in-memory env selection."""
    calls = {"setenv": [], "validated": 0}
    settings = SimpleNamespace(ENV=env)
    settings.setenv = lambda new_env: (calls["setenv"].append(new_env), setattr(settings, "ENV", new_env))
    settings.validators = SimpleNamespace(
        validate=lambda: calls.__setitem__("validated", calls["validated"] + 1)
    )
    # Nothing persisted -> reads see the settings.toml [DEFAULT] values
    # (e.g. AUTO_UPDATE on), mirrored here.
    bundled_defaults = {"AUTO_UPDATE": True}
    settings.from_env = lambda _env: SimpleNamespace(
        get=lambda key, default=None: bundled_defaults.get(key, default)
    )
    return settings, calls


def test_select_environment_in_memory_does_not_persist(monkeypatch):
    """Ephemeral selection sets the env for this process but must never touch the .env file."""
    settings, calls = _fake_settings("LIVE")
    monkeypatch.setattr(config, "settings", settings)
    monkeypatch.setattr(
        config, "write_env_to_file",
        lambda *a, **k: pytest.fail("select_environment_in_memory must not persist to .env"),
    )

    config.select_environment_in_memory("TEST")

    assert settings.ENV == "TEST"
    assert calls["setenv"] == ["TEST"]
    assert calls["validated"] == 1


def test_check_command_uses_ephemeral_env(monkeypatch, tmp_path):
    """`check --client TEST` must report env=TEST in the file without persisting the switch."""
    settings, _ = _fake_settings("LIVE")
    monkeypatch.setattr(config, "settings", settings)
    monkeypatch.setattr(config, "DEFAULT_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(config, "initialize_config", lambda: settings)
    monkeypatch.setattr("redfetch.config_firstrun.is_configured", lambda *a, **k: True)
    monkeypatch.setattr(main.auth, "has_stored_credentials", lambda: True)
    monkeypatch.setattr(main.auth, "initialize_keyring", lambda: None)
    monkeypatch.setattr(main.store, "initialize_db", lambda db_name: None)
    monkeypatch.setattr(main.store, "get_db_path", lambda db_name: ":memory:")

    def _must_not_persist(*a, **k):
        raise AssertionError("check must not persist the environment")

    monkeypatch.setattr(config, "switch_environment", _must_not_persist)
    monkeypatch.setattr(config, "write_env_to_file", _must_not_persist)
    monkeypatch.setattr(main.utils, "get_vvmq_path", lambda: r"D:\MQ\VanillaMQ_TEST")

    async def fake_check(db_path):
        return "ok", [{"resource_id": "4", "name": "KissAssist", "available_version_id": 1240}]

    monkeypatch.setattr(main, "_check_command_async", fake_check)

    with pytest.raises(typer.Exit) as exc_info:
        main.check_command(client=Env.TEST)
    assert exc_info.value.exit_code == 0

    on_disk = _read_status(tmp_path)
    assert on_disk["env"] == "TEST"
    assert on_disk["auth_state"] == "ok"
    assert len(on_disk["updates"]["items"]) == 1
    assert on_disk["managed_path"] == r"D:\MQ\VanillaMQ_TEST"
    # Post-init writes echo the promotion policy (default on) for MQ's spawn decision.
    assert on_disk["auto_update"] is True


def test_check_command_not_configured_writes_verdict(monkeypatch, tmp_path):
    """Not configured at all: still record a verdict (exit 0) honoring the requested env, no updates."""
    monkeypatch.setattr(config, "DEFAULT_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr("redfetch.config_firstrun.is_configured", lambda *a, **k: False)
    monkeypatch.setattr(
        config, "initialize_config",
        lambda: pytest.fail("not-configured path must not initialize config"),
    )

    with pytest.raises(typer.Exit) as exc_info:
        main.check_command(client=Env.EMU)
    assert exc_info.value.exit_code == 0

    on_disk = _read_status(tmp_path)
    assert on_disk["auth_state"] == "not_configured"
    assert on_disk["env"] == "EMU"
    assert on_disk["updates"]["items"] == []
    # Not configured: redfetch can't resolve a managed tree, so MQ won't gate.
    assert on_disk["managed_path"] is None


def test_check_command_needs_login_writes_verdict(monkeypatch, tmp_path):
    """Configured but missing credentials: record needs_login (exit 0) without running a sync."""
    settings, _ = _fake_settings("LIVE")
    monkeypatch.setattr(config, "settings", settings)
    monkeypatch.setattr(config, "DEFAULT_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(config, "initialize_config", lambda: settings)
    monkeypatch.setattr("redfetch.config_firstrun.is_configured", lambda *a, **k: True)
    monkeypatch.setattr(main.auth, "initialize_keyring", lambda: None)
    monkeypatch.setattr(main.auth, "has_stored_credentials", lambda: False)
    monkeypatch.setattr(main.utils, "get_vvmq_path", lambda: r"D:\MQ\VanillaMQ_LIVE")

    def _must_not_run(*a, **k):
        raise AssertionError("needs_login path must not start a sync")

    monkeypatch.setattr(main, "_check_command_async", _must_not_run)

    with pytest.raises(typer.Exit) as exc_info:
        main.check_command(client=None)
    assert exc_info.value.exit_code == 0

    on_disk = _read_status(tmp_path)
    assert on_disk["auth_state"] == "needs_login"
    assert on_disk["env"] == "LIVE"
    assert on_disk["updates"]["items"] == []
    assert on_disk["managed_path"] == r"D:\MQ\VanillaMQ_LIVE"
    assert on_disk["auto_update"] is True
