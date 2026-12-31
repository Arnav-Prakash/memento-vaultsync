from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from memento_vaultsync import cli, doctor
from memento_vaultsync.doctor import CheckResult, has_failures, run_diagnostics
from memento_vaultsync.templates import save_template


class _FakeClient:
    def __init__(self, folders: list[dict[str, Any]]) -> None:
        self._folders = folders

    def status(self) -> dict[str, Any]:
        return {"myID": "SELF-1234-ABCD"}

    def devices(self) -> list[dict[str, Any]]:
        return [{"deviceID": "SELF-1234-ABCD", "name": "Omarchy"}]

    def folders(self) -> list[dict[str, Any]]:
        return self._folders


def _write_cfg(
    path: Path,
    default_vault: Path | None = None,
    *,
    mode: int = 0o600,
) -> Path:
    lines = [
        "[syncthing]",
        'gui_url = "http://127.0.0.1:8384"',
        'api_key = "test-api-key"',
    ]
    if default_vault is not None:
        lines.extend(["", "[vaults]", f'default_path = "{default_vault}"'])
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    if os.name == "posix":
        os.chmod(path, mode)
    return path


def test_doctor_healthy_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = tmp_path / "ArnavsLifeOS"
    (vault / ".obsidian").mkdir(parents=True)
    (vault / ".obsidian" / "app.json").write_text("{}\n", encoding="utf-8")
    (vault / ".git").mkdir()
    (vault / ".stignore").write_text("// ignore git\n(?d).git\n", encoding="utf-8")

    templates_dir = tmp_path / "templates"
    save_template(vault, "default", templates_dir=templates_dir)
    cfg_path = _write_cfg(tmp_path / "config.toml", default_vault=vault)

    monkeypatch.setattr(doctor, "git_is_installed", lambda: True)
    monkeypatch.setattr(doctor, "git_identity_configured", lambda: True)
    monkeypatch.setattr(doctor, "gh_is_installed", lambda: True)
    monkeypatch.setattr(doctor, "gh_is_authenticated", lambda: True)

    results = run_diagnostics(
        config_path=cfg_path,
        templates_dir=templates_dir,
        client_factory=lambda _u, _k: _FakeClient(
            [{"id": "lifeos", "path": str(vault)}]
        ),
    )

    assert not has_failures(results)
    safety = [r for r in results if r.name == "Sync safety: ArnavsLifeOS"]
    assert len(safety) == 1 and safety[0].status == "ok"


def test_doctor_flags_missing_stignore_and_conflicts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "UnsafeVault"
    (vault / ".obsidian").mkdir(parents=True)
    (vault / ".git").mkdir()
    (vault / "note.sync-conflict-20261231.md").write_text("dup\n", encoding="utf-8")
    cfg_path = _write_cfg(tmp_path / "config.toml", default_vault=vault)

    monkeypatch.setattr(doctor, "git_is_installed", lambda: True)
    monkeypatch.setattr(doctor, "git_identity_configured", lambda: True)
    monkeypatch.setattr(doctor, "gh_is_installed", lambda: True)
    monkeypatch.setattr(doctor, "gh_is_authenticated", lambda: True)

    results = run_diagnostics(
        config_path=cfg_path,
        templates_dir=tmp_path / "templates",
        client_factory=lambda _u, _k: _FakeClient(
            [{"id": "unsafe", "path": str(vault)}]
        ),
    )

    by_name = {r.name: r for r in results}
    assert by_name["Sync safety: UnsafeVault"].status == "fail"
    assert by_name["Conflicts: UnsafeVault"].status == "warn"
    assert has_failures(results)


def test_doctor_flags_insecure_plaintext_permissions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if os.name != "posix":
        pytest.skip("POSIX permission test")

    cfg_path = _write_cfg(tmp_path / "config.toml", mode=0o644)
    monkeypatch.setattr(doctor, "git_is_installed", lambda: True)
    monkeypatch.setattr(doctor, "git_identity_configured", lambda: True)
    monkeypatch.setattr(doctor, "gh_is_installed", lambda: True)
    monkeypatch.setattr(doctor, "gh_is_authenticated", lambda: True)

    results = run_diagnostics(
        config_path=cfg_path,
        templates_dir=tmp_path / "templates",
        client_factory=lambda _u, _k: _FakeClient([]),
    )

    perm = next(r for r in results if r.name == "Config permissions")
    assert perm.status == "fail"


def test_doctor_missing_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor, "git_is_installed", lambda: True)
    monkeypatch.setattr(doctor, "git_identity_configured", lambda: True)
    monkeypatch.setattr(doctor, "gh_is_installed", lambda: True)
    monkeypatch.setattr(doctor, "gh_is_authenticated", lambda: True)

    results = run_diagnostics(
        config_path=tmp_path / "missing.toml",
        templates_dir=tmp_path / "templates",
    )
    assert results[0].name == "Config file"
    assert results[0].status == "fail"
    assert has_failures(results)


def test_cli_doctor_json_and_strict(monkeypatch: pytest.MonkeyPatch) -> None:
    sample = [
        CheckResult("Config file", "ok", "/tmp/config.toml"),
        CheckResult("Saved templates", "warn", "none saved yet", "save one"),
    ]
    monkeypatch.setattr(cli, "run_diagnostics", lambda **_kw: sample)

    runner = CliRunner()
    res_ok = runner.invoke(cli.app, ["doctor", "--json"])
    assert res_ok.exit_code == 0, res_ok.output
    data = json.loads(res_ok.output)
    assert data["summary"] == {"ok": 1, "warn": 1, "fail": 0}
    assert len(data["checks"]) == 2

    res_strict = runner.invoke(cli.app, ["doctor", "--strict"])
    assert res_strict.exit_code == 1
