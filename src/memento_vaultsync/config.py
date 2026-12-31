from __future__ import annotations

import os
import tomllib
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

import keyring
import tomli_w
from keyring.errors import KeyringError
from platformdirs import user_config_dir

APP_NAME = "memento-vaultsync"
KEYRING_SERVICE = APP_NAME
KEYRING_USER = "syncthing_api_key"
CONFIG_DIR = Path(user_config_dir(APP_NAME))
CONFIG_PATH = CONFIG_DIR / "config.toml"


@dataclass(frozen=True)
class SyncthingConfig:
    config_xml: Path
    gui_url: str
    api_key: str


def syncthing_config_candidates() -> list[Path]:
    """Return candidate paths for Syncthing's config.xml across OSes."""
    home = Path.home()
    candidates: list[Path] = []

    xdg_state = Path(os.environ.get("XDG_STATE_HOME", home / ".local" / "state"))
    xdg_config = Path(os.environ.get("XDG_CONFIG_HOME", home / ".config"))
    candidates.extend(
        [
            xdg_state / "syncthing" / "config.xml",
            xdg_config / "syncthing" / "config.xml",
            home / "Library" / "Application Support" / "Syncthing" / "config.xml",
        ]
    )

    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        candidates.append(Path(local_app_data) / "Syncthing" / "config.xml")

    return candidates


def normalize_gui_url(raw_address: str, tls: bool = False) -> str:
    """Convert Syncthing's gui/address bind string into a client URL."""
    addr = raw_address.strip()
    if addr.startswith(("http://", "https://")):
        return addr.rstrip("/")

    scheme = "https" if tls else "http"
    if addr.startswith("0.0.0.0:"):
        addr = "127.0.0.1:" + addr.split(":", 1)[1]
    elif addr.startswith("[::]:"):
        addr = "127.0.0.1:" + addr.split("]:", 1)[1]
    elif addr.startswith(":"):
        addr = "127.0.0.1" + addr

    return f"{scheme}://{addr.rstrip('/')}"


def discover_syncthing() -> SyncthingConfig | None:
    """Locate and parse the first readable Syncthing config.xml."""
    for path in syncthing_config_candidates():
        if not path.is_file():
            continue
        try:
            root = ET.parse(path).getroot()
        except (ET.ParseError, OSError):
            continue

        gui = root.find("gui")
        if gui is None:
            continue

        address_el = gui.find("address")
        apikey_el = gui.find("apikey")
        address = (
            address_el.text.strip()
            if address_el is not None and address_el.text
            else ""
        )
        api_key = (
            apikey_el.text.strip() if apikey_el is not None and apikey_el.text else ""
        )
        tls = gui.attrib.get("tls", "false").lower() == "true"

        if address and api_key:
            return SyncthingConfig(
                config_xml=path,
                gui_url=normalize_gui_url(address, tls=tls),
                api_key=api_key,
            )

    return None


def _save_api_key_keyring(api_key: str) -> bool:
    try:
        keyring.set_password(KEYRING_SERVICE, KEYRING_USER, api_key)
        return True
    except (KeyringError, RuntimeError):
        return False


def save_config(
    gui_url: str,
    api_key: str,
    default_vault: str = "",
) -> tuple[Path, str]:
    """Persist settings to config.toml and store API key in keyring if available."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    stored_in_keyring = _save_api_key_keyring(api_key)

    data: dict[str, dict[str, str]] = {
        "syncthing": {
            "gui_url": gui_url.rstrip("/"),
        }
    }
    if stored_in_keyring:
        data["syncthing"]["api_key_backend"] = "keyring"
    else:
        data["syncthing"]["api_key"] = api_key

    if default_vault.strip():
        data["vaults"] = {"default_path": str(Path(default_vault).expanduser())}

    with CONFIG_PATH.open("wb") as f:
        tomli_w.dump(data, f)

    try:
        os.chmod(CONFIG_PATH, 0o600)
    except OSError:
        pass

    backend = "keyring" if stored_in_keyring else "config.toml (0600)"
    return CONFIG_PATH, backend


def load_config() -> dict:
    """Load config.toml as a dict."""
    if not CONFIG_PATH.is_file():
        raise FileNotFoundError(
            f"Config not found at {CONFIG_PATH}. Run 'vaultsync init' first."
        )
    with CONFIG_PATH.open("rb") as f:
        return tomllib.load(f)


def get_api_key(cfg: dict) -> str:
    """Resolve Syncthing API key from keyring or config.toml."""
    syncthing = cfg.get("syncthing", {})
    if syncthing.get("api_key_backend") == "keyring":
        try:
            secret = keyring.get_password(KEYRING_SERVICE, KEYRING_USER)
            if secret:
                return secret
        except (KeyringError, RuntimeError):
            pass
    return syncthing.get("api_key", "")
