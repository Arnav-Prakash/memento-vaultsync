from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest
from keyring.errors import KeyringError

from memento_vaultsync import config


@pytest.mark.parametrize(
    ("raw", "tls", "expected"),
    [
        ("127.0.0.1:8384", False, "http://127.0.0.1:8384"),
        ("0.0.0.0:8384", False, "http://127.0.0.1:8384"),
        ("[::]:8384", False, "http://127.0.0.1:8384"),
        (":8384", True, "https://127.0.0.1:8384"),
        ("https://127.0.0.1:8384/", False, "https://127.0.0.1:8384"),
    ],
)
def test_normalize_gui_url(raw: str, tls: bool, expected: str) -> None:
    assert config.normalize_gui_url(raw, tls=tls) == expected


def test_discover_syncthing_reads_xdg_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = tmp_path / "state"
    xml_dir = state_dir / "syncthing"
    xml_dir.mkdir(parents=True)
    xml_path = xml_dir / "config.xml"
    xml_path.write_text(
        """<configuration>
  <gui enabled="true" tls="false">
    <address>127.0.0.1:8384</address>
    <apikey>test-secret-key</apikey>
  </gui>
</configuration>
""",
        encoding="utf-8",
    )

    monkeypatch.setattr(config.Path, "home", lambda: tmp_path)
    monkeypatch.setenv("XDG_STATE_HOME", str(state_dir))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv("LOCALAPPDATA", raising=False)

    found = config.discover_syncthing()
    assert found is not None
    assert found.config_xml == xml_path
    assert found.gui_url == "http://127.0.0.1:8384"
    assert found.api_key == "test-secret-key"


def test_save_and_load_config_fallback_without_keyring(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_dir = tmp_path / "memento-vaultsync"
    cfg_path = cfg_dir / "config.toml"
    monkeypatch.setattr(config, "CONFIG_DIR", cfg_dir)
    monkeypatch.setattr(config, "CONFIG_PATH", cfg_path)

    def _fail_set(*_args: object, **_kwargs: object) -> None:
        raise KeyringError("No backend")

    monkeypatch.setattr(config.keyring, "set_password", _fail_set)

    saved_path, backend = config.save_config(
        "http://127.0.0.1:8384/",
        "fallback-key-1234",
        default_vault="~/ArnavsLifeOS",
    )
    assert saved_path == cfg_path
    assert backend == "config.toml (0600)"

    if os.name == "posix":
        mode = stat.S_IMODE(cfg_path.stat().st_mode)
        assert mode == 0o600

    loaded = config.load_config()
    assert loaded["syncthing"]["gui_url"] == "http://127.0.0.1:8384"
    assert config.get_api_key(loaded) == "fallback-key-1234"
