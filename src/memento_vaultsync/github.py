from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

VALID_REPO_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)?$")
GITHUB_URL_RE = re.compile(r"(?:https://github\.com/\S+|git@github\.com:\S+)")

OBSIDIAN_GITIGNORE = """# Obsidian device-specific state & cache
.obsidian/workspace.json
.obsidian/workspace-mobile.json
.obsidian/workspace-*.json
.obsidian/cache/
.trash/

# Syncthing metadata & conflict files
.stfolder/
.stversions/
.stignore
*.sync-conflict-*

# Local auth / secrets
auth.json
token.json
tokens.json
credentials.json
secrets.json
.env
.env.*
*.pem
*.key

# OS clutter
.DS_Store
Thumbs.db
"""

SYNCTHING_STIGNORE = """// Keep .git local so Syncthing never corrupts repos
.git
.obsidian/workspace.json
.obsidian/workspace-mobile.json
.obsidian/workspace-*.json
.obsidian/cache
.trash
.DS_Store
Thumbs.db
"""


class GitHubError(RuntimeError):
    """Raised when a local Git or GitHub CLI operation fails."""


def validate_repo_name(name: str) -> str:
    clean = name.strip()
    if not clean or ".." in clean or not VALID_REPO_NAME_RE.match(clean):
        raise ValueError(
            "Repository name may contain only letters, numbers, '.', '_', '-', "
            "or a single 'owner/repo' slash."
        )
    return clean


def git_is_installed() -> bool:
    return shutil.which("git") is not None


def gh_is_installed() -> bool:
    return shutil.which("gh") is not None


def gh_is_authenticated(timeout: float = 5.0) -> bool:
    if not gh_is_installed():
        return False
    try:
        proc = subprocess.run(
            ["gh", "auth", "status"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


def git_identity_configured(timeout: float = 5.0) -> bool:
    if not git_is_installed():
        return False
    try:
        name = subprocess.run(
            ["git", "config", "user.name"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        email = subprocess.run(
            ["git", "config", "user.email"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return (
        name.returncode == 0
        and bool(name.stdout.strip())
        and email.returncode == 0
        and bool(email.stdout.strip())
    )


def _run_cmd(
    args: list[str],
    *,
    cwd: Path,
    timeout: float = 30.0,
) -> subprocess.CompletedProcess[str]:
    try:
        proc = subprocess.run(
            args,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise GitHubError(f"Failed to run '{' '.join(args)}': {exc}") from exc

    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip() or "unknown error"
        raise GitHubError(f"Command '{' '.join(args)}' failed: {detail}")
    return proc


def write_vault_scaffolding(
    vault_path: Path,
    vault_name: str,
    *,
    include_stignore: bool = True,
) -> list[str]:
    """Create starter .gitignore, README.md, and optional .stignore if absent."""
    created: list[str] = []
    files: list[tuple[str, str]] = [
        (".gitignore", OBSIDIAN_GITIGNORE),
        ("README.md", f"# {vault_name}\n"),
    ]
    if include_stignore:
        files.append((".stignore", SYNCTHING_STIGNORE))

    for filename, content in files:
        target = vault_path / filename
        if not target.exists():
            target.write_text(content, encoding="utf-8")
            created.append(filename)
    return created


def init_git_repo(
    vault_path: Path,
    commit_message: str = "chore: initialize vault",
) -> None:
    """Initialize a Git repository on 'main' and create the initial commit."""
    if not git_is_installed():
        raise GitHubError("git is not installed.")
    if not git_identity_configured():
        raise GitHubError(
            "Git user.name or user.email is not set. Run 'git config --global'."
        )

    resolved = vault_path.expanduser().resolve()
    if (resolved / ".git").exists():
        raise GitHubError(f"Git repository already exists at {resolved}.")

    _run_cmd(["git", "init", "-b", "main"], cwd=resolved, timeout=10.0)
    _run_cmd(["git", "add", "."], cwd=resolved, timeout=10.0)
    _run_cmd(["git", "commit", "-m", commit_message], cwd=resolved, timeout=10.0)


def create_github_repo(
    vault_path: Path,
    repo_name: str,
    *,
    private: bool = True,
    remote: str = "origin",
    description: str = "",
) -> str:
    """Create a GitHub repository via 'gh' and push the vault's initial commit."""
    clean_name = validate_repo_name(repo_name)
    if not gh_is_installed():
        raise GitHubError("GitHub CLI ('gh') is not installed.")
    if not gh_is_authenticated():
        raise GitHubError("GitHub CLI is not authenticated. Run 'gh auth login'.")

    resolved = vault_path.expanduser().resolve()
    visibility = "--private" if private else "--public"
    cmd = [
        "gh",
        "repo",
        "create",
        clean_name,
        visibility,
        "--source",
        ".",
        "--remote",
        remote,
        "--push",
    ]
    if description.strip():
        cmd.extend(["--description", description.strip()])

    proc = _run_cmd(cmd, cwd=resolved, timeout=60.0)
    combined = f"{proc.stdout}\n{proc.stderr}"
    match = GITHUB_URL_RE.search(combined)
    return match.group(0).rstrip(".,)") if match else clean_name
