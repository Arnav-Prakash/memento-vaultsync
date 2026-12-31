from __future__ import annotations

import os
import re
import stat
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from memento_vaultsync import config
from memento_vaultsync.github import (
    gh_is_authenticated,
    gh_is_installed,
    git_identity_configured,
    git_is_installed,
)
from memento_vaultsync.syncthing import SyncthingClient, SyncthingError
from memento_vaultsync.templates import list_templates

CheckStatus = Literal["ok", "warn", "fail"]

_MODIFIER_RE = re.compile(r"^\(\?[a-zA-Z]+\)")
_GIT_IGNORE_PATTERNS = frozenset(
    {".git", "/.git", ".git/", "/.git/", "**/.git", "**/.git/"}
)


@dataclass(frozen=True)
class CheckResult:
    name: str
    status: CheckStatus
    detail: str
    fix: str = ""


def _stignore_excludes_git(stignore_path: Path) -> bool:
    try:
        lines = stignore_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return False

    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("//"):
            continue
        normalized = _MODIFIER_RE.sub("", line).strip()
        if normalized in _GIT_IGNORE_PATTERNS:
            return True
    return False


def _find_sync_conflicts(vault_path: Path, limit: int = 20) -> list[Path]:
    conflicts: list[Path] = []
    skip_dirs = {".git", ".stversions", ".trash"}
    for current_root, dirnames, filenames in os.walk(vault_path):
        dirnames[:] = [d for d in sorted(dirnames) if d not in skip_dirs]
        for filename in sorted(filenames):
            if ".sync-conflict-" in filename:
                conflicts.append(Path(current_root) / filename)
                if len(conflicts) >= limit:
                    return conflicts
    return conflicts


def _short_id(device_id: str) -> str:
    return device_id.split("-", 1)[0] if device_id else "unknown"


def _check_config_and_syncthing(
    cfg_path: Path,
    client_factory: Callable[[str, str], SyncthingClient],
) -> tuple[list[CheckResult], dict | None, list[dict]]:
    results: list[CheckResult] = []
    syncthing_folders: list[dict] = []

    if not cfg_path.is_file():
        results.append(
            CheckResult(
                name="Config file",
                status="fail",
                detail=f"missing at {cfg_path}",
                fix="Run 'vaultsync init'",
            )
        )
        return results, None, syncthing_folders

    try:
        with cfg_path.open("rb") as f:
            cfg = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        results.append(
            CheckResult(
                name="Config file",
                status="fail",
                detail=f"unreadable or invalid TOML ({exc})",
                fix="Fix or regenerate via 'vaultsync init'",
            )
        )
        return results, None, syncthing_folders

    results.append(CheckResult("Config file", "ok", str(cfg_path)))

    syncthing_cfg = cfg.get("syncthing", {})
    uses_keyring = syncthing_cfg.get("api_key_backend") == "keyring"

    if os.name == "posix":
        mode = stat.S_IMODE(cfg_path.stat().st_mode)
        if mode & 0o077:
            perm_status: CheckStatus = "warn" if uses_keyring else "fail"
            results.append(
                CheckResult(
                    name="Config permissions",
                    status=perm_status,
                    detail=f"mode {oct(mode)} allows group/other access",
                    fix=f"chmod 600 {cfg_path}",
                )
            )
        else:
            results.append(CheckResult("Config permissions", "ok", f"mode {oct(mode)}"))

    gui_url = str(syncthing_cfg.get("gui_url", "")).strip()
    api_key = config.get_api_key(cfg)

    if uses_keyring:
        if api_key:
            results.append(
                CheckResult("API key storage", "ok", "stored in system keyring")
            )
        else:
            results.append(
                CheckResult(
                    name="API key storage",
                    status="fail",
                    detail="keyring entry missing or unavailable",
                    fix="Unlock keyring or re-run 'vaultsync init'",
                )
            )
    elif api_key:
        results.append(
            CheckResult(
                name="API key storage",
                status="warn",
                detail="stored in config.toml fallback",
                fix="Enable a Secret Service keyring if available",
            )
        )
    else:
        results.append(
            CheckResult(
                name="API key storage",
                status="fail",
                detail="API key missing",
                fix="Run 'vaultsync init'",
            )
        )

    if not gui_url or not api_key:
        results.append(
            CheckResult(
                name="Syncthing API",
                status="fail",
                detail="gui_url or API key missing",
                fix="Run 'vaultsync init'",
            )
        )
        return results, cfg, syncthing_folders

    client = client_factory(gui_url, api_key)
    try:
        status_data = client.status()
        my_id = _short_id(str(status_data.get("myID", "")))
        results.append(
            CheckResult("Syncthing API", "ok", f"online ({my_id}) at {gui_url}")
        )
    except SyncthingError as exc:
        results.append(
            CheckResult(
                name="Syncthing API",
                status="fail",
                detail=f"unreachable ({exc})",
                fix="Start Syncthing or verify gui_url/API key",
            )
        )
        return results, cfg, syncthing_folders

    try:
        devs = client.devices()
        syncthing_folders = client.folders()
        results.append(
            CheckResult(
                name="Syncthing config",
                status="ok",
                detail=f"{len(devs)} device(s), {len(syncthing_folders)} folder(s)",
            )
        )
    except SyncthingError as exc:
        results.append(
            CheckResult(
                name="Syncthing config",
                status="warn",
                detail=f"could not list devices/folders ({exc})",
            )
        )

    return results, cfg, syncthing_folders


def _check_vaults_and_templates(
    cfg: dict | None,
    syncthing_folders: list[dict],
    templates_dir: Path | None,
    extra_vaults: list[Path] | None,
) -> list[CheckResult]:
    results: list[CheckResult] = []

    records = list_templates(templates_dir=templates_dir)
    if records:
        results.append(
            CheckResult("Saved templates", "ok", f"{len(records)} template(s)")
        )
    else:
        results.append(
            CheckResult(
                name="Saved templates",
                status="warn",
                detail="none saved yet",
                fix="Run 'vaultsync template save default'",
            )
        )

    default_raw = (cfg or {}).get("vaults", {}).get("default_path", "").strip()
    default_path = Path(default_raw).expanduser().resolve() if default_raw else None
    if default_path is None:
        results.append(
            CheckResult(
                name="Default vault",
                status="warn",
                detail="not configured",
                fix="Set default_path via 'vaultsync init'",
            )
        )
    elif not default_path.is_dir():
        results.append(
            CheckResult(
                name="Default vault",
                status="warn",
                detail=f"path not found: {default_path}",
                fix="Mount its drive or re-run 'vaultsync init'",
            )
        )
    elif not (default_path / ".obsidian").is_dir():
        results.append(
            CheckResult(
                name="Default vault",
                status="warn",
                detail=f"missing .obsidian/ inside {default_path}",
            )
        )
    else:
        results.append(CheckResult("Default vault", "ok", str(default_path)))

    # Map Syncthing-managed paths for .stignore and mount checks
    synced_paths: dict[Path, str] = {}
    for folder in syncthing_folders:
        raw_path = folder.get("path")
        if not raw_path:
            continue
        folder_id = str(folder.get("id") or folder.get("label") or raw_path)
        resolved = Path(str(raw_path)).expanduser().resolve()
        synced_paths[resolved] = folder_id
        if not resolved.exists():
            results.append(
                CheckResult(
                    name=f"Folder: {folder_id}",
                    status="warn",
                    detail=f"path missing on disk ({resolved})",
                    fix="Check if its drive is mounted or update Syncthing",
                )
            )

    inspect_paths: list[tuple[Path, str | None]] = []
    seen: set[Path] = set()

    for resolved, folder_id in synced_paths.items():
        if resolved not in seen and resolved.is_dir():
            seen.add(resolved)
            inspect_paths.append((resolved, folder_id))

    candidates: list[Path] = []
    if default_path is not None:
        candidates.append(default_path)
    for extra in extra_vaults or []:
        candidates.append(extra.expanduser().resolve())

    for cand in candidates:
        if cand in seen:
            continue
        seen.add(cand)
        if not cand.is_dir():
            results.append(
                CheckResult(
                    name=f"Vault: {cand.name}",
                    status="fail",
                    detail=f"directory not found ({cand})",
                )
            )
            continue
        inspect_paths.append((cand, synced_paths.get(cand)))

    for vpath, st_id in inspect_paths:
        is_vault = (vpath / ".obsidian").is_dir() or (
            extra_vaults is not None
            and vpath in {p.expanduser().resolve() for p in extra_vaults}
        )
        has_git = (vpath / ".git").exists()
        stignore = vpath / ".stignore"

        if st_id is not None and has_git:
            if not stignore.is_file():
                results.append(
                    CheckResult(
                        name=f"Sync safety: {vpath.name}",
                        status="fail",
                        detail=(
                            f"Syncthing folder '{st_id}' has .git/ with no .stignore"
                        ),
                        fix=f"Add '.git' to {stignore}",
                    )
                )
            elif not _stignore_excludes_git(stignore):
                results.append(
                    CheckResult(
                        name=f"Sync safety: {vpath.name}",
                        status="fail",
                        detail=f".stignore in '{st_id}' does not exclude .git",
                        fix=f"Add '.git' line to {stignore}",
                    )
                )
            else:
                results.append(
                    CheckResult(
                        name=f"Sync safety: {vpath.name}",
                        status="ok",
                        detail=f"'{st_id}' excludes .git via .stignore",
                    )
                )

        if is_vault:
            conflicts = _find_sync_conflicts(vpath)
            if conflicts:
                suffix = "+" if len(conflicts) >= 20 else ""
                results.append(
                    CheckResult(
                        name=f"Conflicts: {vpath.name}",
                        status="warn",
                        detail=f"{len(conflicts)}{suffix} sync-conflict file(s) found",
                        fix="Inspect and merge *.sync-conflict-* files",
                    )
                )

    return results


def _check_git_and_gh() -> list[CheckResult]:
    results: list[CheckResult] = []

    if not git_is_installed():
        results.append(
            CheckResult(
                name="Git",
                status="fail",
                detail="git not found in PATH",
                fix="Install git (e.g. sudo pacman -S git)",
            )
        )
    elif not git_identity_configured():
        results.append(
            CheckResult(
                name="Git",
                status="warn",
                detail="user.name or user.email is unset",
                fix="Set with 'git config --global'",
            )
        )
    else:
        results.append(CheckResult("Git", "ok", "installed and identity configured"))

    if not gh_is_installed():
        results.append(
            CheckResult(
                name="GitHub CLI",
                status="warn",
                detail="gh not installed (needed for vaultsync new)",
                fix="sudo pacman -S github-cli",
            )
        )
    elif not gh_is_authenticated():
        results.append(
            CheckResult(
                name="GitHub CLI",
                status="warn",
                detail="not authenticated",
                fix="Run 'gh auth login'",
            )
        )
    else:
        results.append(CheckResult("GitHub CLI", "ok", "authenticated"))

    return results


def run_diagnostics(
    *,
    config_path: Path | None = None,
    templates_dir: Path | None = None,
    vault_paths: list[Path] | None = None,
    client_factory: Callable[[str, str], SyncthingClient] = SyncthingClient,
) -> list[CheckResult]:
    cfg_path = config_path if config_path is not None else config.CONFIG_PATH
    cfg_results, cfg, folders = _check_config_and_syncthing(cfg_path, client_factory)
    vault_results = _check_vaults_and_templates(
        cfg,
        folders,
        templates_dir,
        vault_paths,
    )
    tool_results = _check_git_and_gh()
    return [*cfg_results, *vault_results, *tool_results]


def summarize_results(results: list[CheckResult]) -> dict[str, int]:
    counts = {"ok": 0, "warn": 0, "fail": 0}
    for item in results:
        counts[item.status] += 1
    return counts


def has_failures(results: list[CheckResult], *, strict: bool = False) -> bool:
    return any(
        item.status == "fail" or (strict and item.status == "warn") for item in results
    )
