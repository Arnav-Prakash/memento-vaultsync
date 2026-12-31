from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from memento_vaultsync import cli, github
from memento_vaultsync.templates import save_template


@pytest.mark.parametrize(
    "name",
    ["StudyVault", "my-vault.2026", "arnav/StudyVault"],
)
def test_validate_repo_name_accepts_valid(name: str) -> None:
    assert github.validate_repo_name(name) == name


@pytest.mark.parametrize(
    "name",
    ["", "bad name", "../escape", "a/b/c"],
)
def test_validate_repo_name_rejects_invalid(name: str) -> None:
    with pytest.raises(ValueError):
        github.validate_repo_name(name)


def test_write_vault_scaffolding_preserves_existing(tmp_path: Path) -> None:
    vault = tmp_path / "VaultA"
    vault.mkdir()
    existing_gitignore = vault / ".gitignore"
    existing_gitignore.write_text("# custom\n", encoding="utf-8")

    created = github.write_vault_scaffolding(vault, "VaultA", include_stignore=True)

    assert created == ["README.md", ".stignore"]
    assert existing_gitignore.read_text(encoding="utf-8") == "# custom\n"
    stignore = (vault / ".stignore").read_text(encoding="utf-8")
    assert ".git" in stignore


def test_create_github_repo_builds_gh_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: dict[str, Any] = {}

    monkeypatch.setattr(github, "gh_is_installed", lambda: True)
    monkeypatch.setattr(github, "gh_is_authenticated", lambda: True)

    def _fake_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        captured["args"] = args
        captured["cwd"] = kwargs.get("cwd")
        return subprocess.CompletedProcess(
            args=args,
            returncode=0,
            stdout="https://github.com/arnav/StudyVault\n",
            stderr="",
        )

    monkeypatch.setattr(github.subprocess, "run", _fake_run)

    url = github.create_github_repo(tmp_path, "StudyVault", private=True)
    assert url == "https://github.com/arnav/StudyVault"
    assert captured["args"][:5] == ["gh", "repo", "create", "StudyVault", "--private"]
    assert "--push" in captured["args"]
    assert captured["cwd"] == tmp_path.resolve()


class _FakeSyncthing:
    def __init__(self) -> None:
        self.added: list[dict[str, Any]] = []

    def status(self) -> dict[str, Any]:
        return {"myID": "SELF-111"}

    def devices(self) -> list[dict[str, Any]]:
        return [
            {"deviceID": "SELF-111", "name": "Omarchy"},
            {"deviceID": "PEER-222", "name": "MacBook"},
        ]

    def find_folder_by_id(self, _folder_id: str) -> None:
        return None

    def find_folder_by_path(self, _path: Path) -> None:
        return None

    def add_folder(
        self,
        folder_id: str,
        label: str,
        path: Path,
        device_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        assert (path / ".stignore").is_file()
        entry = {
            "id": folder_id,
            "label": label,
            "path": path,
            "device_ids": device_ids or [],
        }
        self.added.append(entry)
        return entry


def test_cli_new_orchestrates_template_github_and_syncthing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src_vault = tmp_path / "TemplateSource"
    (src_vault / ".obsidian").mkdir(parents=True)
    (src_vault / ".obsidian" / "app.json").write_text("{}\n", encoding="utf-8")

    templates_dir = tmp_path / "templates"
    save_template(src_vault, "default", templates_dir=templates_dir)

    fake_st = _FakeSyncthing()
    git_calls: list[str] = []

    monkeypatch.setattr(cli, "get_templates_dir", lambda: templates_dir)
    monkeypatch.setattr(
        cli,
        "apply_template",
        lambda name, target, **_kw: __import__(
            "memento_vaultsync.templates", fromlist=["apply_template"]
        ).apply_template(name, target, templates_dir=templates_dir),
    )
    monkeypatch.setattr(cli, "_load_client", lambda: ({}, fake_st))
    monkeypatch.setattr(cli, "git_is_installed", lambda: True)
    monkeypatch.setattr(cli, "git_identity_configured", lambda: True)
    monkeypatch.setattr(cli, "gh_is_installed", lambda: True)
    monkeypatch.setattr(cli, "gh_is_authenticated", lambda: True)
    monkeypatch.setattr(
        cli,
        "init_git_repo",
        lambda path, commit_message="": git_calls.append(f"init:{path.name}"),
    )
    monkeypatch.setattr(
        cli,
        "create_github_repo",
        lambda _path, repo_name, **_kw: f"https://github.com/arnav/{repo_name}",
    )

    target = tmp_path / "NotesTest"
    runner = CliRunner()
    result = runner.invoke(
        cli.app,
        [
            "new",
            "NotesTest",
            "--path",
            str(target),
            "--template",
            "default",
            "--device",
            "MacBook",
            "--no-prompt",
        ],
    )

    assert result.exit_code == 0, result.output
    assert (target / ".obsidian" / "app.json").is_file()
    assert (target / ".gitignore").is_file()
    assert (target / ".stignore").is_file()
    assert git_calls == ["init:NotesTest"]
    assert fake_st.added[0]["id"] == "notestest"
    assert fake_st.added[0]["device_ids"] == ["PEER-222"]
    assert "https://github.com/arnav/NotesTest" in result.output
