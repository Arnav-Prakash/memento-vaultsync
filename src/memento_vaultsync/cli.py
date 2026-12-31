from __future__ import annotations

import json
import re
from dataclasses import asdict
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from memento_vaultsync import __version__
from memento_vaultsync.config import (
    CONFIG_PATH,
    discover_syncthing,
    get_api_key,
    load_config,
    save_config,
)
from memento_vaultsync.doctor import (
    has_failures,
    run_diagnostics,
    summarize_results,
)
from memento_vaultsync.github import (
    GitHubError,
    create_github_repo,
    gh_is_authenticated,
    gh_is_installed,
    git_identity_configured,
    git_is_installed,
    init_git_repo,
    validate_repo_name,
    write_vault_scaffolding,
)
from memento_vaultsync.syncthing import SyncthingClient, SyncthingError
from memento_vaultsync.templates import (
    apply_template,
    get_templates_dir,
    list_templates,
    save_template,
    validate_template_name,
)

app = typer.Typer(
    name="vaultsync",
    help="Automate Obsidian vaults synced with Syncthing and backed up to GitHub.",
    no_args_is_help=True,
)
template_app = typer.Typer(
    name="template",
    help="Save, list, and apply clean .obsidian/ vault templates.",
    no_args_is_help=True,
)
app.add_typer(template_app, name="template")

console = Console()


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"memento-vaultsync {__version__}")
        raise typer.Exit()


@app.callback()
def _main_callback(
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            "-V",
            callback=_version_callback,
            is_eager=True,
            help="Show version and exit.",
        ),
    ] = False,
) -> None:
    """Manage Obsidian vaults synced with Syncthing and backed up to GitHub."""


def _mask_key(key: str) -> str:
    return f"...{key[-4:]}" if len(key) > 4 else "****"


def _short_id(device_id: str) -> str:
    return device_id.split("-", 1)[0] if device_id else "unknown"


def _slugify_folder_id(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")
    if not slug:
        raise ValueError("Vault name must contain at least one letter or digit.")
    return slug


def _gh_status() -> str:
    if not gh_is_installed():
        return "[yellow]not installed[/yellow]"
    return (
        "[green]authenticated[/green]"
        if gh_is_authenticated()
        else "[yellow]not logged in[/yellow]"
    )


def _load_client() -> tuple[dict, SyncthingClient]:
    try:
        cfg = load_config()
    except FileNotFoundError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    gui_url = cfg.get("syncthing", {}).get("gui_url", "")
    api_key = get_api_key(cfg)
    if not gui_url or not api_key:
        console.print(
            "[red]Syncthing URL or API key missing.[/red] Run 'vaultsync init'."
        )
        raise typer.Exit(code=1)

    return cfg, SyncthingClient(gui_url, api_key)


def _resolve_target_dir(name: str, explicit_path: str | None) -> Path:
    if explicit_path:
        return Path(explicit_path).expanduser().resolve()
    if "/" in name or "\\" in name or name in {".", ".."}:
        raise ValueError("Vault name cannot contain path separators; use --path.")
    try:
        default_vault = load_config().get("vaults", {}).get("default_path", "")
    except FileNotFoundError:
        default_vault = ""
    if default_vault:
        parent = Path(default_vault).expanduser().resolve().parent
        if parent.is_dir():
            return parent / name
    return Path.cwd() / name


def _resolve_devices(
    peers: list[dict],
    queries: list[str] | None,
    *,
    no_prompt: bool,
) -> list[tuple[str, str]]:
    """Return list of (deviceID, display_name) pairs selected for sharing."""
    if not peers:
        return []

    if queries:
        selected: list[tuple[str, str]] = []
        seen: set[str] = set()
        for raw in queries:
            needle = raw.strip().lower()
            matches: list[dict] = []
            for dev in peers:
                dev_id = str(dev.get("deviceID", ""))
                dev_name = str(dev.get("name") or "")
                short = _short_id(dev_id).lower()
                if (
                    dev_id.lower() == needle
                    or short == needle
                    or dev_id.lower().startswith(needle)
                    or (dev_name and dev_name.lower() == needle)
                ):
                    matches.append(dev)
            if not matches:
                available = ", ".join(
                    f"{d.get('name') or '(unnamed)'} "
                    f"({_short_id(str(d.get('deviceID', '')))})"
                    for d in peers
                )
                raise ValueError(
                    f"No Syncthing peer matched '{raw}'. Available: {available}"
                )
            if len(matches) > 1:
                raise ValueError(
                    f"'{raw}' matched multiple peers; use a longer device ID prefix."
                )
            match = matches[0]
            dev_id = str(match["deviceID"])
            if dev_id not in seen:
                seen.add(dev_id)
                selected.append((dev_id, str(match.get("name") or _short_id(dev_id))))
        return selected

    if no_prompt:
        return []

    console.print("\n[bold]Available Syncthing peers:[/bold]")
    for idx, dev in enumerate(peers, start=1):
        label = str(dev.get("name") or "(unnamed)")
        console.print(f"  {idx}. {label} ({_short_id(str(dev.get('deviceID', '')))})")

    raw_choice = typer.prompt(
        "Share with device numbers (comma-separated, Enter for local-only)",
        default="",
        show_default=False,
    ).strip()
    if not raw_choice:
        return []

    selected = []
    seen = set()
    for part in raw_choice.split(","):
        token = part.strip()
        if not token:
            continue
        if not token.isdigit():
            raise ValueError(
                f"Invalid selection '{token}'; use comma-separated numbers."
            )
        index = int(token)
        if index < 1 or index > len(peers):
            raise ValueError(f"Selection '{index}' is out of range (1-{len(peers)}).")
        dev = peers[index - 1]
        dev_id = str(dev["deviceID"])
        if dev_id not in seen:
            seen.add(dev_id)
            selected.append((dev_id, str(dev.get("name") or _short_id(dev_id))))
    return selected


@app.command()
def init(
    skip_verify: bool = typer.Option(
        False,
        "--skip-verify",
        help="Skip live Syncthing REST API verification.",
    ),
) -> None:
    """Discover Syncthing credentials and write config.toml."""
    console.print("[bold cyan]memento-vaultsync setup[/bold cyan]\n")
    detected = discover_syncthing()

    if detected:
        console.print(f"[green]Found Syncthing config:[/green] {detected.config_xml}")
        console.print(f"  GUI URL : {detected.gui_url}")
        console.print(f"  API Key : {_mask_key(detected.api_key)}\n")
        gui_url = typer.prompt("Syncthing GUI URL", default=detected.gui_url)
        use_detected_key = typer.confirm("Use detected API key?", default=True)
        api_key = (
            detected.api_key
            if use_detected_key
            else typer.prompt("Syncthing API key", hide_input=True)
        )
    else:
        console.print(
            "[yellow]No Syncthing config.xml found automatically.[/yellow] "
            "Enter details manually.\n"
        )
        gui_url = typer.prompt("Syncthing GUI URL", default="http://127.0.0.1:8384")
        api_key = typer.prompt("Syncthing API key", hide_input=True)

    default_vault = typer.prompt(
        "Default Obsidian vault path (optional, e.g. path to ArnavsLifeOS)",
        default="",
        show_default=False,
    )

    if not skip_verify:
        client = SyncthingClient(gui_url, api_key)
        try:
            status_data = client.status()
            device_id = status_data.get("myID", "unknown")
            console.print(
                f"\n[green]Connected to Syncthing.[/green] Device ID: {device_id}"
            )
        except SyncthingError as exc:
            console.print(f"\n[yellow]Could not reach Syncthing:[/yellow] {exc}")
            if not typer.confirm("Save configuration anyway?", default=True):
                raise typer.Exit(code=1) from exc

    path, key_backend = save_config(gui_url, api_key, default_vault=default_vault)
    console.print(f"\n[green]Saved config:[/green] {path}")
    console.print(f"[green]API key storage:[/green] {key_backend}")


@app.command()
def status() -> None:
    """Display current configuration, tool checks, and Syncthing status."""
    cfg, client = _load_client()
    default_vault = cfg.get("vaults", {}).get("default_path", "—")

    table = Table(title="memento-vaultsync status")
    table.add_column("Setting", style="bold")
    table.add_column("Value")
    table.add_row("Config file", str(CONFIG_PATH))
    table.add_row("Syncthing URL", client.gui_url)
    table.add_row("API key", _mask_key(client.api_key))
    table.add_row("Default vault", default_vault)

    try:
        data = client.status()
        my_id = _short_id(data.get("myID", ""))
        table.add_row("Syncthing", f"[green]online[/green] ({my_id})")
        try:
            devs = client.devices()
            table.add_row("Devices", str(len(devs)))
        except SyncthingError as exc:
            table.add_row("Devices", f"[red]error[/red] ({exc})")
        try:
            flds = client.folders()
            table.add_row("Folders", str(len(flds)))
        except SyncthingError as exc:
            table.add_row("Folders", f"[red]error[/red] ({exc})")
    except SyncthingError as exc:
        table.add_row("Syncthing", f"[red]unreachable[/red] ({exc})")

    git_state = (
        "[green]installed[/green]" if git_is_installed() else "[red]missing[/red]"
    )
    table.add_row("Git", git_state)
    table.add_row("GitHub CLI", _gh_status())

    console.print(table)


@app.command()
def devices() -> None:
    """List Syncthing devices known to this node."""
    _, client = _load_client()
    try:
        my_id = client.status().get("myID", "")
        device_list = client.devices()
    except SyncthingError as exc:
        console.print(f"[red]Could not query Syncthing:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    table = Table(title="Syncthing devices")
    table.add_column("Name", style="bold")
    table.add_column("Short ID")
    table.add_column("Role")
    table.add_column("Paused")

    for dev in device_list:
        dev_id = str(dev.get("deviceID", ""))
        name = str(dev.get("name") or "(unnamed)")
        role = "this node" if dev_id == my_id else "peer"
        paused = "yes" if dev.get("paused") else "no"
        table.add_row(name, _short_id(dev_id), role, paused)

    console.print(table)


@app.command("new")
def new_vault(
    name: str = typer.Argument(..., help="Name for the new Obsidian vault."),
    path: str | None = typer.Option(
        None,
        "--path",
        "-p",
        help="Target directory (defaults beside default_path or in cwd).",
    ),
    template: str | None = typer.Option(
        None,
        "--template",
        "-t",
        help="Saved .obsidian/ template name to apply.",
    ),
    syncthing: bool = typer.Option(
        True,
        "--syncthing/--no-syncthing",
        help="Register the vault in Syncthing and write .stignore.",
    ),
    folder_id: str | None = typer.Option(
        None,
        "--folder-id",
        help="Custom Syncthing folder ID (defaults to slugified vault name).",
    ),
    device: Annotated[
        list[str] | None,
        typer.Option(
            "--device",
            "-d",
            help="Peer device name, short ID, or full ID (repeatable).",
        ),
    ] = None,
    github: bool = typer.Option(
        True,
        "--github/--no-github",
        help="Initialize Git and create/push a GitHub repository via 'gh'.",
    ),
    repo: str | None = typer.Option(
        None,
        "--repo",
        help="GitHub repo name or owner/repo (defaults to vault name).",
    ),
    public: bool = typer.Option(
        False,
        "--public",
        help="Create a public GitHub repository instead of private.",
    ),
    no_prompt: bool = typer.Option(
        False,
        "--no-prompt",
        help="Skip interactive prompts (local-only if no --device is given).",
    ),
) -> None:
    """Create a new vault, apply a template, share via Syncthing, and push to GitHub."""
    # Pre-flight validation before modifying disk or remote services
    try:
        target_dir = _resolve_target_dir(name, path)
        clean_template = validate_template_name(template) if template else None
        resolved_folder_id = (
            folder_id.strip() if folder_id else _slugify_folder_id(name)
        )
        repo_name = validate_repo_name(repo or name) if github else ""
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    if target_dir.exists() and any(target_dir.iterdir()):
        console.print(f"[red]Target directory is not empty:[/red] {target_dir}")
        raise typer.Exit(code=1)

    if clean_template:
        tpl_dir = get_templates_dir() / clean_template / "obsidian"
        if not tpl_dir.is_dir():
            console.print(
                f"[red]Template '{clean_template}' not found.[/red] "
                "Run 'vaultsync template list'."
            )
            raise typer.Exit(code=1)

    if github:
        if not git_is_installed() or not git_identity_configured():
            console.print(
                "[red]Git is missing or user.name/user.email is not configured.[/red]"
            )
            raise typer.Exit(code=1)
        if not gh_is_installed() or not gh_is_authenticated():
            console.print(
                "[red]GitHub CLI is missing or not authenticated.[/red] "
                "Run 'gh auth login' or pass --no-github."
            )
            raise typer.Exit(code=1)

    client: SyncthingClient | None = None
    selected_peers: list[tuple[str, str]] = []
    if syncthing:
        _, client = _load_client()
        try:
            my_id = str(client.status().get("myID", ""))
            if client.find_folder_by_id(resolved_folder_id) is not None:
                console.print(
                    f"[red]Syncthing folder ID '{resolved_folder_id}' already exists."
                    "[/red] Pass --folder-id to choose another."
                )
                raise typer.Exit(code=1)
            if client.find_folder_by_path(target_dir) is not None:
                console.print(
                    f"[red]Path is already registered in Syncthing:[/red] {target_dir}"
                )
                raise typer.Exit(code=1)
            peers = [
                d
                for d in client.devices()
                if d.get("deviceID") and str(d.get("deviceID")) != my_id
            ]
            selected_peers = _resolve_devices(peers, device, no_prompt=no_prompt)
        except (SyncthingError, ValueError) as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(code=1) from exc

    # Create local vault structure
    target_dir.mkdir(parents=True, exist_ok=True)
    applied_count = 0
    if clean_template:
        applied_count = apply_template(clean_template, target_dir)

    scaffold_files = write_vault_scaffolding(
        target_dir,
        name,
        include_stignore=syncthing,
    )

    # Git + GitHub
    repo_display = "skipped"
    if github:
        try:
            init_git_repo(target_dir, commit_message=f"chore: initialize vault {name}")
            repo_url = create_github_repo(
                target_dir,
                repo_name,
                private=not public,
            )
            visibility_label = "public" if public else "private"
            repo_display = f"{repo_url} ({visibility_label})"
        except (GitHubError, ValueError) as exc:
            console.print(
                f"\n[yellow]Vault created at {target_dir}, "
                f"but Git/GitHub step failed:[/yellow] {exc}"
            )
            raise typer.Exit(code=1) from exc

    # Syncthing registration (after .stignore is already on disk)
    syncthing_display = "skipped"
    if syncthing and client is not None:
        peer_ids = [dev_id for dev_id, _ in selected_peers]
        try:
            client.add_folder(
                resolved_folder_id,
                name,
                target_dir,
                device_ids=peer_ids,
            )
            peer_names = (
                ", ".join(label for _, label in selected_peers)
                if selected_peers
                else "local-only"
            )
            syncthing_display = f"{resolved_folder_id} ({peer_names})"
        except SyncthingError as exc:
            console.print(
                f"\n[yellow]Vault created at {target_dir}, "
                f"but Syncthing registration failed:[/yellow] {exc}"
            )
            raise typer.Exit(code=1) from exc

    table = Table(title=f"Created vault: {name}")
    table.add_column("Field", style="bold")
    table.add_column("Value")
    table.add_row("Path", str(target_dir))
    table.add_row(
        "Template",
        f"{clean_template} ({applied_count} file(s))" if clean_template else "none",
    )
    table.add_row("Scaffolded", ", ".join(scaffold_files) or "none")
    table.add_row("GitHub", repo_display)
    table.add_row("Syncthing", syncthing_display)
    console.print()
    console.print(table)


@template_app.command("save")
def template_save(
    name: str = typer.Argument(..., help="Name for the saved template."),
    vault: str | None = typer.Option(
        None,
        "--vault",
        "-v",
        help="Source vault path (defaults to vaults.default_path from config.toml).",
    ),
    force: bool = typer.Option(
        False,
        "--force",
        "-f",
        help="Overwrite an existing template with the same name.",
    ),
    no_redact: bool = typer.Option(
        False,
        "--no-redact",
        help="Skip blanking secret-like keys inside JSON files.",
    ),
) -> None:
    """Snapshot a clean .obsidian/ blueprint from an existing vault."""
    raw_vault = vault
    if not raw_vault:
        try:
            cfg = load_config()
            raw_vault = cfg.get("vaults", {}).get("default_path", "")
        except FileNotFoundError:
            raw_vault = ""

    if not raw_vault:
        console.print(
            "[red]No vault path given.[/red] Pass --vault or set default_path via "
            "'vaultsync init'."
        )
        raise typer.Exit(code=1)

    try:
        snapshot = save_template(
            Path(raw_vault),
            name,
            overwrite=force,
            redact_secrets=not no_redact,
        )
    except (ValueError, FileNotFoundError, FileExistsError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    console.print(f"[green]Saved template:[/green] {snapshot.name}")
    console.print(f"  Destination : {snapshot.destination}")
    console.print(f"  Copied      : {len(snapshot.copied_files)} file(s)")
    console.print(f"  Skipped     : {len(snapshot.skipped_paths)} item(s)")
    console.print(f"  Redacted    : {len(snapshot.redacted_keys)} key(s)")

    if snapshot.skipped_paths:
        preview = snapshot.skipped_paths[:10]
        console.print("\n[dim]Skipped:[/dim]")
        for item in preview:
            console.print(f"  - {item}")
        if len(snapshot.skipped_paths) > len(preview):
            remaining = len(snapshot.skipped_paths) - len(preview)
            console.print(f"  - ... and {remaining} more")

    if snapshot.redacted_keys:
        console.print("\n[yellow]Redacted JSON keys (values blanked):[/yellow]")
        for key_path in snapshot.redacted_keys[:10]:
            console.print(f"  - {key_path}")
        if len(snapshot.redacted_keys) > 10:
            console.print(f"  - ... and {len(snapshot.redacted_keys) - 10} more")


@template_app.command("list")
def template_list() -> None:
    """List saved .obsidian/ vault templates."""
    records = list_templates()
    if not records:
        console.print(
            "[yellow]No templates saved yet.[/yellow] Run "
            "'vaultsync template save <name> --vault <path>'."
        )
        return

    table = Table(title="Saved vault templates")
    table.add_column("Name", style="bold")
    table.add_column("Files", justify="right")
    table.add_column("Skipped", justify="right")
    table.add_column("Redacted", justify="right")
    table.add_column("Source Vault")

    for rec in records:
        table.add_row(
            str(rec.get("name", "—")),
            str(rec.get("copied_count", 0)),
            str(rec.get("skipped_count", 0)),
            str(rec.get("redacted_count", 0)),
            str(rec.get("source_vault", "—")),
        )
    console.print(table)


@template_app.command("apply")
def template_apply(
    name: str = typer.Argument(..., help="Template name to apply."),
    vault: str = typer.Argument(..., help="Target vault directory."),
    force: bool = typer.Option(
        False,
        "--force",
        "-f",
        help="Overwrite an existing .obsidian/ folder in the target vault.",
    ),
) -> None:
    """Copy a saved template's .obsidian/ folder into a target vault."""
    try:
        count = apply_template(name, Path(vault), overwrite=force)
    except (ValueError, FileNotFoundError, FileExistsError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    console.print(
        f"[green]Applied template '{name}'[/green] ({count} file(s)) to {vault}"
    )


@app.command("doctor")
def doctor(
    vault: Annotated[
        list[str] | None,
        typer.Option(
            "--vault",
            "-v",
            help="Additional vault path to inspect (repeatable).",
        ),
    ] = None,
    strict: Annotated[
        bool,
        typer.Option(
            "--strict",
            help="Exit non-zero on warnings as well as failures.",
        ),
    ] = False,
    json_output: Annotated[
        bool,
        typer.Option(
            "--json",
            help="Print diagnostics as JSON.",
        ),
    ] = False,
) -> None:
    """Run health checks on config, Syncthing, .stignore safety, Git, and gh."""
    extra_paths = [Path(item) for item in vault] if vault else None
    results = run_diagnostics(vault_paths=extra_paths)
    counts = summarize_results(results)

    if json_output:
        payload = {
            "summary": counts,
            "checks": [asdict(item) for item in results],
        }
        typer.echo(json.dumps(payload, indent=2))
    else:
        style_map = {
            "ok": "[green]PASS[/green]",
            "warn": "[yellow]WARN[/yellow]",
            "fail": "[red]FAIL[/red]",
        }
        table = Table(title="memento-vaultsync doctor")
        table.add_column("Status", width=6)
        table.add_column("Check", style="bold")
        table.add_column("Detail")
        table.add_column("Fix")
        for item in results:
            table.add_row(
                style_map[item.status],
                item.name,
                item.detail,
                item.fix or "—",
            )
        console.print(table)
        console.print(
            f"[green]{counts['ok']} passed[/green], "
            f"[yellow]{counts['warn']} warning(s)[/yellow], "
            f"[red]{counts['fail']} failed[/red]"
        )

    if has_failures(results, strict=strict):
        raise typer.Exit(code=1)
