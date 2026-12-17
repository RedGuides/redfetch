"""Helpers shared across the test suite."""
import os

import pytest
from dynaconf import Dynaconf
from rich.text import Text

from redfetch import config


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


def _install_macroquest(tmp_path, env="LIVE"):
    """Puts MacroQuest.exe where _install_settings' bundled settings look for it."""
    folder = tmp_path / "Downloads" / f"VanillaMQ_{env}"
    folder.mkdir(parents=True)
    (folder / "MacroQuest.exe").write_bytes(b"MZ")
    return folder
