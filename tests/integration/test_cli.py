from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from mwrc import __version__
from mwrc.cli import main
from mwrc.context import get_context

EVENTS = ("chat", "init", "print", "ListPlugins")


def run_cli(*args: str, cwd: Path | None = None, plugin_dir: Path | None = None) -> int:
    previous = os.getcwd()
    previous_plugin_dir = os.environ.get("MWRC_PLUGIN_DIR")
    try:
        if cwd is not None:
            os.chdir(cwd)
        if plugin_dir is not None:
            os.environ["MWRC_PLUGIN_DIR"] = str(plugin_dir)
        return main(list(args))
    finally:
        os.chdir(previous)
        if previous_plugin_dir is None:
            os.environ.pop("MWRC_PLUGIN_DIR", None)
        else:
            os.environ["MWRC_PLUGIN_DIR"] = previous_plugin_dir


def test_check_from_an_unrelated_cwd_registers_four_events(tmp_path: Path) -> None:
    config = tmp_path / "cfg.json"
    config.write_text('{"token": "t"}', encoding="utf-8")
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    assert run_cli("--config", str(config), "--check", cwd=tmp_path, plugin_dir=plugins) == 0
    context = get_context()
    for kind in EVENTS:
        assert context.bus.subscriber_count(kind) == 1, kind


def test_check_with_a_relative_plugin_dir_resolves_against_root(tmp_path: Path) -> None:
    config = tmp_path / "cfg.json"
    config.write_text('{"token": "t"}', encoding="utf-8")
    assert run_cli("--config", str(config), "--check", cwd=tmp_path) == 0
    context = get_context()
    assert context.paths.plugin_dir.is_absolute()
    assert context.paths.plugin_dir.is_dir()


def test_check_reports_an_unknown_key_with_exit_2(tmp_path: Path, capsys) -> None:
    config = tmp_path / "cfg.json"
    config.write_text('{"port": 1, "typo": 1}', encoding="utf-8")
    assert run_cli("--config", str(config), "--check") == 2
    assert "typo" in capsys.readouterr().err


def test_legacy_bindaddr_maps_to_host(tmp_path: Path) -> None:
    config = tmp_path / "cfg.json"
    config.write_text(
        json.dumps({"bindaddr": "0.0.0.0", "bindport": 1234, "token": "t"}), encoding="utf-8"
    )
    assert run_cli("--config", str(config), "--check") == 0
    context = get_context()
    assert context.config.host == "0.0.0.0"
    assert context.config.port == 1234


def test_cli_flags_override_the_config(tmp_path: Path) -> None:
    config = tmp_path / "cfg.json"
    config.write_text('{"token": "t"}', encoding="utf-8")
    assert (
        run_cli(
            "--config",
            str(config),
            "--check",
            "--host",
            "::1",
            "--port",
            "9999",
            "--token",
            "override",
            "--no-hotreload",
        )
        == 0
    )
    context = get_context()
    assert context.config.host == "::1"
    assert context.config.port == 9999
    assert context.config.token == "override"
    assert context.hotreload_enabled is False


def test_first_run_creates_a_config_with_a_token(tmp_path: Path) -> None:
    config = tmp_path / "cfg.json"
    assert run_cli("--config", str(config), "--check") == 0
    payload = json.loads(config.read_text(encoding="utf-8"))
    assert len(payload["token"]) == 43
    assert oct(os.stat(config).st_mode & 0o777) == "0o600"


def test_check_does_not_mint_a_token_into_an_existing_config(tmp_path: Path) -> None:
    config = tmp_path / "cfg.json"
    body = '{\n  "host": "127.0.0.1",\n  "token": ""\n}\n'
    config.write_text(body, encoding="utf-8")
    assert run_cli("--config", str(config), "--check") == 0
    assert config.read_text(encoding="utf-8") == body


def test_doctor_subcommand_exits_2_on_a_broken_config(tmp_path: Path) -> None:
    config = tmp_path / "cfg.json"
    config.write_text("{", encoding="utf-8")
    assert run_cli("doctor", "--config", str(config)) == 2


def test_doctor_show_token_pipes_cleanly(tmp_path: Path, capsys) -> None:
    config = tmp_path / "cfg.json"
    config.write_text('{"token": "the-whole-token-value"}', encoding="utf-8")
    assert run_cli("doctor", "--config", str(config), "--show-token") == 0
    assert capsys.readouterr().out == "the-whole-token-value\n"


def test_module_entry_point_works_outside_the_repo(tmp_path: Path) -> None:
    config = tmp_path / "cfg.json"
    config.write_text('{"token": "t"}', encoding="utf-8")
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    completed = subprocess.run(
        [sys.executable, "-m", "mwrc.cli", "--config", str(config), "--check"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        env={**os.environ, "MWRC_PLUGIN_DIR": str(plugins)},
        timeout=60,
    )
    assert completed.returncode == 0, completed.stderr
    assert "config check passed" in completed.stdout


def test_version_flag_prints_the_package_version(tmp_path: Path) -> None:
    completed = subprocess.run(
        [sys.executable, "-m", "mwrc.cli", "--version"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert completed.returncode == 0
    assert __version__ in completed.stdout
