from __future__ import annotations

import json
from pathlib import Path

import pytest

from memento_vaultsync.templates import (
    apply_template,
    list_templates,
    save_template,
)


def _make_sample_vault(root: Path) -> Path:
    obs = root / ".obsidian"
    plugin = obs / "plugins" / "sample-plugin"
    cache = obs / "cache"
    plugin.mkdir(parents=True)
    cache.mkdir(parents=True)

    (obs / "app.json").write_text('{"vimMode": true}\n', encoding="utf-8")
    (obs / "workspace.json").write_text('{"left": {}}\n', encoding="utf-8")
    (obs / "workspace-mobile.json").write_text("{}\n", encoding="utf-8")
    (obs / "auth.json").write_text('{"session": "secret"}\n', encoding="utf-8")
    (obs / "notes.sync-conflict-20261231.json").write_text("{}\n", encoding="utf-8")
    (cache / "index.bin").write_bytes(b"123")
    (plugin / "data.json").write_text(
        json.dumps(
            {
                "theme": "minimal",
                "apiKey": "sk-live-secret",
                "nested": {"access_token": "tok-123", "tokenCount": 4},
            }
        ),
        encoding="utf-8",
    )
    return root


def test_save_template_filters_and_redacts(tmp_path: Path) -> None:
    vault = _make_sample_vault(tmp_path / "ArnavsLifeOS")
    store = tmp_path / "templates"

    snap = save_template(vault, "default", templates_dir=store)

    assert "app.json" in snap.copied_files
    assert "plugins/sample-plugin/data.json" in snap.copied_files
    assert "workspace.json" in snap.skipped_paths
    assert "workspace-mobile.json" in snap.skipped_paths
    assert "auth.json" in snap.skipped_paths
    assert "notes.sync-conflict-20261231.json" in snap.skipped_paths
    assert "cache/" in snap.skipped_paths

    saved_data = json.loads(
        (
            store / "default" / "obsidian" / "plugins" / "sample-plugin" / "data.json"
        ).read_text(encoding="utf-8")
    )
    assert saved_data["theme"] == "minimal"
    assert saved_data["apiKey"] == ""
    assert saved_data["nested"]["access_token"] == ""
    assert saved_data["nested"]["tokenCount"] == 4
    assert len(snap.redacted_keys) == 2


def test_list_and_apply_template(tmp_path: Path) -> None:
    vault = _make_sample_vault(tmp_path / "SourceVault")
    store = tmp_path / "templates"
    target = tmp_path / "NewVault"

    save_template(vault, "minimal", templates_dir=store)
    records = list_templates(templates_dir=store)
    assert len(records) == 1
    assert records[0]["name"] == "minimal"

    count = apply_template("minimal", target, templates_dir=store)
    assert count == 2
    assert (target / ".obsidian" / "app.json").is_file()
    assert not (target / ".obsidian" / "workspace.json").exists()

    with pytest.raises(FileExistsError):
        apply_template("minimal", target, templates_dir=store)


def test_save_template_missing_obsidian_raises(tmp_path: Path) -> None:
    empty = tmp_path / "NotAVault"
    empty.mkdir()
    with pytest.raises(FileNotFoundError):
        save_template(empty, "broken", templates_dir=tmp_path / "templates")
