from __future__ import annotations

import json
import os
import re
import shutil
from dataclasses import dataclass, field
from datetime import UTC, datetime
from fnmatch import fnmatch
from pathlib import Path
from typing import Any

from memento_vaultsync import config

IGNORED_DIRS = frozenset(
    {
        "cache",
        ".git",
        ".trash",
        ".stfolder",
        ".stversions",
        "__pycache__",
    }
)

IGNORED_FILE_PATTERNS = (
    "workspace.json",
    "workspace-mobile.json",
    "workspace-*.json",
    "*.sync-conflict-*",
    "*.bak",
    "*.pem",
    "*.key",
    "auth.json",
    "token.json",
    "tokens.json",
    "credentials.json",
    "secrets.json",
    ".env",
    ".env.*",
    ".DS_Store",
)

SECRET_KEY_RE = re.compile(
    r"(api[-_]?key|token|secret|password|passwd|credential|private[-_]?key|authorization)",
    re.IGNORECASE,
)

VALID_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


@dataclass
class TemplateSnapshot:
    name: str
    source_vault: Path
    destination: Path
    copied_files: list[str] = field(default_factory=list)
    skipped_paths: list[str] = field(default_factory=list)
    redacted_keys: list[str] = field(default_factory=list)


def get_templates_dir(templates_dir: Path | None = None) -> Path:
    if templates_dir is not None:
        return templates_dir
    return config.CONFIG_DIR / "templates"


def validate_template_name(name: str) -> str:
    clean = name.strip()
    if not clean or not VALID_NAME_RE.match(clean):
        raise ValueError(
            "Template name must start with a letter/number and contain only "
            "letters, numbers, '.', '_', or '-'."
        )
    return clean


def _is_ignored_dir(dirname: str) -> bool:
    return dirname in IGNORED_DIRS or dirname.endswith(".stversions")


def _is_ignored_file(filename: str) -> bool:
    lower = filename.lower()
    return any(fnmatch(lower, pat.lower()) for pat in IGNORED_FILE_PATTERNS)


def _redact_json_secrets(
    value: Any,
    prefix: str = "",
) -> tuple[Any, list[str]]:
    redacted: list[str] = []

    if isinstance(value, dict):
        new_dict: dict[str, Any] = {}
        for k, v in value.items():
            key_path = f"{prefix}.{k}" if prefix else str(k)
            if SECRET_KEY_RE.search(str(k)) and isinstance(v, str) and v.strip():
                new_dict[k] = ""
                redacted.append(key_path)
            else:
                cleaned_v, child_redacted = _redact_json_secrets(v, key_path)
                new_dict[k] = cleaned_v
                redacted.extend(child_redacted)
        return new_dict, redacted

    if isinstance(value, list):
        new_list: list[Any] = []
        for idx, item in enumerate(value):
            item_path = f"{prefix}[{idx}]"
            cleaned_item, child_redacted = _redact_json_secrets(item, item_path)
            new_list.append(cleaned_item)
            redacted.extend(child_redacted)
        return new_list, redacted

    return value, redacted


def save_template(
    vault_path: Path,
    name: str,
    *,
    overwrite: bool = False,
    redact_secrets: bool = True,
    templates_dir: Path | None = None,
) -> TemplateSnapshot:
    """Snapshot a clean .obsidian/ directory into the local template store."""
    clean_name = validate_template_name(name)
    resolved_vault = vault_path.expanduser().resolve()
    source_obsidian = resolved_vault / ".obsidian"

    if not source_obsidian.is_dir():
        raise FileNotFoundError(f"No .obsidian/ folder found at {source_obsidian}")

    base_dir = get_templates_dir(templates_dir)
    template_root = base_dir / clean_name
    if template_root.exists():
        if not overwrite:
            raise FileExistsError(
                f"Template '{clean_name}' already exists at {template_root}. "
                "Use --force to overwrite."
            )
        shutil.rmtree(template_root)

    dest_obsidian = template_root / "obsidian"
    dest_obsidian.mkdir(parents=True, exist_ok=True)

    snapshot = TemplateSnapshot(
        name=clean_name,
        source_vault=resolved_vault,
        destination=template_root,
    )

    for current_root, dirnames, filenames in os.walk(source_obsidian):
        root_path = Path(current_root)
        kept_dirs: list[str] = []
        for d in sorted(dirnames):
            rel_dir = (root_path / d).relative_to(source_obsidian).as_posix()
            if _is_ignored_dir(d):
                snapshot.skipped_paths.append(f"{rel_dir}/")
            else:
                kept_dirs.append(d)
        dirnames[:] = kept_dirs

        for filename in sorted(filenames):
            src_file = root_path / filename
            rel_file = src_file.relative_to(source_obsidian).as_posix()
            if _is_ignored_file(filename):
                snapshot.skipped_paths.append(rel_file)
                continue

            dst_file = dest_obsidian / rel_file
            dst_file.parent.mkdir(parents=True, exist_ok=True)

            wrote_redacted = False
            if redact_secrets and src_file.suffix.lower() == ".json":
                try:
                    raw = src_file.read_text(encoding="utf-8")
                    parsed = json.loads(raw)
                except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                    parsed = None

                if parsed is not None:
                    cleaned, redacted = _redact_json_secrets(parsed)
                    if redacted:
                        dst_file.write_text(
                            json.dumps(cleaned, indent=2, ensure_ascii=False) + "\n",
                            encoding="utf-8",
                        )
                        for key_path in redacted:
                            snapshot.redacted_keys.append(f"{rel_file}:{key_path}")
                        wrote_redacted = True

            if not wrote_redacted:
                shutil.copy2(src_file, dst_file)

            snapshot.copied_files.append(rel_file)

    manifest = {
        "name": clean_name,
        "source_vault": str(resolved_vault),
        "created_at": datetime.now(UTC).isoformat(),
        "copied_count": len(snapshot.copied_files),
        "skipped_count": len(snapshot.skipped_paths),
        "redacted_count": len(snapshot.redacted_keys),
    }
    (template_root / "manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n",
        encoding="utf-8",
    )

    return snapshot


def list_templates(templates_dir: Path | None = None) -> list[dict[str, Any]]:
    """Return metadata records for all saved templates."""
    base_dir = get_templates_dir(templates_dir)
    if not base_dir.is_dir():
        return []

    records: list[dict[str, Any]] = []
    for entry in sorted(base_dir.iterdir()):
        if not entry.is_dir():
            continue
        obs_dir = entry / "obsidian"
        manifest_path = entry / "manifest.json"
        if not obs_dir.is_dir():
            continue

        if manifest_path.is_file():
            try:
                data = json.loads(manifest_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    data.setdefault("name", entry.name)
                    records.append(data)
                    continue
            except (OSError, json.JSONDecodeError):
                pass

        file_count = sum(1 for p in obs_dir.rglob("*") if p.is_file())
        records.append(
            {
                "name": entry.name,
                "source_vault": "—",
                "copied_count": file_count,
                "skipped_count": 0,
                "redacted_count": 0,
            }
        )
    return records


def apply_template(
    name: str,
    target_vault: Path,
    *,
    overwrite: bool = False,
    templates_dir: Path | None = None,
) -> int:
    """Copy a saved .obsidian/ template into a target vault directory."""
    clean_name = validate_template_name(name)
    src_obsidian = get_templates_dir(templates_dir) / clean_name / "obsidian"
    if not src_obsidian.is_dir():
        raise FileNotFoundError(
            f"Template '{clean_name}' not found under "
            f"{get_templates_dir(templates_dir)}"
        )

    resolved_target = target_vault.expanduser().resolve()
    dst_obsidian = resolved_target / ".obsidian"
    if dst_obsidian.exists():
        if not overwrite:
            raise FileExistsError(
                f"{dst_obsidian} already exists. Use --force to overwrite."
            )
        shutil.rmtree(dst_obsidian)

    resolved_target.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src_obsidian, dst_obsidian)
    return sum(1 for p in dst_obsidian.rglob("*") if p.is_file())
