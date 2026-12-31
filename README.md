# memento-vaultsync

A Python CLI for automating Obsidian vaults that sync over Syncthing and stay
version-controlled on GitHub.

## Features

- **`vaultsync init`** — Auto-discovers Syncthing's `config.xml` across Linux,
  macOS, and Windows, verifies REST connectivity, and stores the API key in the
  system keyring (with a `0600` `config.toml` fallback).
- **`vaultsync status` / `devices`** — Checks Syncthing reachability,
  device/folder counts, Git, and GitHub CLI (`gh`) status.
- **`vaultsync template save|list|apply`** — Snapshots a clean `.obsidian/`
  blueprint while skipping workspace state, caches, conflict files, and
  credential filenames, and blanking secret-like JSON string values in plugin
  configs.
- **`vaultsync new`** — Scaffolds a new vault from a template, writes
  `.gitignore` and `.stignore` (excluding `.git/` from Syncthing), initializes
  Git on `main`, creates and pushes a GitHub repo via `gh`, and registers the
  folder in Syncthing.
- **`vaultsync doctor`** — Audits config permissions, keyring storage,
  Syncthing reachability, template availability, `.stignore` safety for `.git/`,
  sync-conflict files, Git identity, and `gh` authentication (`--vault`,
  `--strict`, `--json`).

## Requirements

- Python 3.11+
- Syncthing (running locally for API commands)
- `git` and GitHub CLI (`gh`, authenticated via `gh auth login` for repo creation)

## Installation

From source with [`uv`](https://docs.astral.sh/uv/):

```bash
uv tool install .
```

For local development:

```bash
uv sync
uv run vaultsync --help
```

## Quickstart

```bash
vaultsync init
vaultsync template save default --vault /path/to/your/vault
vaultsync new StudyVault --template default
vaultsync doctor
```

Pass `--no-github` or `--no-syncthing` to `vaultsync new` to skip either
integration, and `--device` (repeatable) with `--no-prompt` for non-interactive
runs.

## Security Defaults

- API keys prefer the OS keyring via `keyring`; fallback writes to `config.toml`
  use POSIX mode `0600`.
- Template snapshots omit `workspace*.json`, `cache/`, `*.sync-conflict-*`, and
  auth/token filenames, and blank string values for secret-like JSON keys.
- Vault scaffolding writes `.stignore` before Syncthing registration so `.git/`
  stays local on each machine.

## Collaborators

- **Arnav Prakash** — Creator & maintainer
- **Gemini (Google)** — AI collaborator

## License

MIT
