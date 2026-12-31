from __future__ import annotations

from typer.testing import CliRunner

from memento_vaultsync import __version__, cli


def test_cli_version_flag() -> None:
    runner = CliRunner()
    result = runner.invoke(cli.app, ["--version"])
    assert result.exit_code == 0
    assert __version__ in result.output


def test_cli_help_lists_core_commands() -> None:
    runner = CliRunner()
    result = runner.invoke(cli.app, ["--help"])
    assert result.exit_code == 0
    for cmd in ("init", "status", "devices", "template", "new", "doctor"):
        assert cmd in result.output
