from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

from loguru import logger

from mwrc import __version__
from mwrc.cli import build_app, check, main
from mwrc.config import AppConfig
from mwrc.context import get_context
from mwrc.paths import AppPaths
from mwrc.runtime import RuntimeSettings

EVENTS = ("chat", "init", "print", "ListPlugins")

LOOP_PLUGIN_BODY = """
import asyncio
import os

from mwrc.api import BasePlugin, host_loop, logger


class LoopProbe(BasePlugin):
    def on_enable(self) -> None:
        loop = host_loop()
        if not loop.is_running():
            raise RuntimeError("on_enable needs the server loop, which is not running")
        logger.info(f"on_enable loop running: {loop.is_running()}")
        asyncio.get_running_loop().create_task(self.tick())

    async def tick(self) -> None:
        marker = os.environ.get("MWRC_PROBE_MARKER")
        if marker:
            with open(marker, "w", encoding="utf-8") as handle:
                handle.write("ran")
"""

PLUGIN_BODY = """
from mwrc.api import BasePlugin, subscribe


class {cls}(BasePlugin):
    def on_enable(self) -> None:
        subscribe("chat", self.handle_chat)

    def handle_chat(self, data):
        self.last = data
"""


def write_plugin(plugin_dir: Path, name: str, *, min_version: str = "") -> Path:
    folder = plugin_dir / name
    folder.mkdir(parents=True)
    manifest: dict[str, object] = {"name": name, "type": "server"}
    if min_version:
        manifest["min_mwrc_version"] = min_version
    (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (folder / "server.py").write_text(PLUGIN_BODY.format(cls=f"{name}Plugin"), encoding="utf-8")
    return folder


def write_loop_plugin(plugin_dir: Path) -> Path:
    folder = plugin_dir / "LoopProbe"
    folder.mkdir(parents=True)
    manifest = {"name": "LoopProbe", "type": "server"}
    (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (folder / "server.py").write_text(LOOP_PLUGIN_BODY, encoding="utf-8")
    return folder


def app_paths(tmp_path: Path, plugins: Path) -> AppPaths:
    return AppPaths(
        root=tmp_path,
        config_file=tmp_path / "config.json",
        log_dir=tmp_path / "logs",
        plugin_dir=plugins,
        state_file=tmp_path / "pluginstate.json",
    )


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


def test_first_run_check_announces_the_token_it_minted(tmp_path: Path, capsys) -> None:
    config = tmp_path / "cfg.json"
    assert run_cli("--config", str(config), "--check") == 0
    payload = json.loads(config.read_text(encoding="utf-8"))
    assert len(payload["token"]) == 43
    assert oct(os.stat(config).st_mode & 0o777) == "0o600"
    assert f"token: {payload['token']}" in capsys.readouterr().out


def test_first_serve_prints_the_token_but_never_logs_it(tmp_path: Path) -> None:
    config = tmp_path / "cfg.json"
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    env = {**os.environ, "MWRC_PLUGIN_DIR": str(plugins), "MWRC_LOG_DIR": str(tmp_path / "logs")}
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "mwrc.cli",
            "--config",
            str(config),
            "--port",
            "0",
            "--no-hotreload",
        ],
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=env,
    )
    try:
        deadline = time.monotonic() + 30
        output = ""
        while time.monotonic() < deadline and "token:" not in output and process.poll() is None:
            line = process.stdout.readline()
            output += line
            if "listening on" in output:
                break
    finally:
        process.send_signal(signal.SIGINT)
        rest, _ = process.communicate(timeout=60)
    output += rest
    token = json.loads(config.read_text(encoding="utf-8"))["token"]
    assert f"token: {token}" in output
    logs = "".join(path.read_text(encoding="utf-8") for path in (tmp_path / "logs").glob("*.log"))
    assert token not in logs


def test_check_refuses_an_empty_token_without_touching_the_file(tmp_path: Path, capsys) -> None:
    config = tmp_path / "cfg.json"
    body = '{\n  "host": "127.0.0.1",\n  "token": ""\n}\n'
    config.write_text(body, encoding="utf-8")
    assert run_cli("--config", str(config), "--check") == 1
    assert config.read_text(encoding="utf-8") == body
    assert "token is empty" in capsys.readouterr().out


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


def test_check_fails_and_names_a_plugin_refused_for_min_version(tmp_path: Path) -> None:
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    write_plugin(plugins, "Future", min_version="99.0.0")
    messages: list[str] = []
    handler = logger.add(lambda m: messages.append(str(m)), level="ERROR")
    try:
        code = check(AppConfig(token="t", port=0), app_paths(tmp_path, plugins), RuntimeSettings())
    finally:
        logger.remove(handler)
    assert code == 1
    joined = "\n".join(messages)
    assert "Future" in joined
    assert "99.0.0" in joined


def test_the_run_path_still_builds_a_tree_with_a_refused_plugin(tmp_path: Path) -> None:
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    write_plugin(plugins, "Future", min_version="99.0.0")
    paths = app_paths(tmp_path, plugins)
    context = build_app(AppConfig(token="t", port=0), paths, RuntimeSettings())
    assert context.require_plugins().discover() == []
    assert context.bus.subscriber_count("chat") == 1


def test_a_port_in_use_prints_one_line_and_no_traceback(tmp_path: Path, capsys) -> None:
    config = tmp_path / "cfg.json"
    config.write_text('{"token": "t"}', encoding="utf-8")
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    holder = socket.socket()
    try:
        holder.bind(("127.0.0.1", 0))
        holder.listen()
        port = holder.getsockname()[1]
        code = run_cli(
            "--config",
            str(config),
            "--port",
            str(port),
            cwd=tmp_path,
            plugin_dir=plugins,
        )
    finally:
        holder.close()
    captured = capsys.readouterr()
    output = captured.out + captured.err
    assert code != 0
    assert f"127.0.0.1:{port} is already in use" in output
    assert "--port" in output
    assert "Traceback" not in output


def test_check_passes_on_a_healthy_tree(tmp_path: Path) -> None:
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    write_plugin(plugins, "Healthy")
    code = check(AppConfig(token="t", port=0), app_paths(tmp_path, plugins), RuntimeSettings())
    assert code == 0


def test_check_enables_a_plugin_that_requires_a_running_loop(tmp_path: Path) -> None:
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    write_loop_plugin(plugins)
    code = check(AppConfig(token="t", port=0), app_paths(tmp_path, plugins), RuntimeSettings())
    assert code == 0
    plugin = get_context().require_plugins().loaded["LoopProbe"]
    assert plugin.enabled is True


def test_on_enable_runs_with_a_live_loop_through_the_real_startup(tmp_path: Path) -> None:
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    write_loop_plugin(plugins)
    config = tmp_path / "cfg.json"
    config.write_text(json.dumps({"host": "127.0.0.1", "port": 0, "token": "t"}), encoding="utf-8")
    marker = tmp_path / "tick-ran"
    env = {
        **os.environ,
        "MWRC_PLUGIN_DIR": str(plugins),
        "MWRC_LOG_DIR": str(tmp_path / "logs"),
        "MWRC_PROBE_MARKER": str(marker),
    }
    process = subprocess.Popen(
        [sys.executable, "-m", "mwrc.cli", "--config", str(config), "--no-hotreload"],
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=env,
    )
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and not marker.exists() and process.poll() is None:
            time.sleep(0.05)
    finally:
        process.send_signal(signal.SIGINT)
        output, _ = process.communicate(timeout=60)
    assert "on_enable loop running: True" in output, output
    assert marker.exists(), f"the task scheduled in on_enable never ran:\n{output}"
    assert marker.read_text(encoding="utf-8") == "ran"
    assert process.returncode == 0, output


def test_log_rotation_and_retention_reach_the_file_sink(tmp_path: Path) -> None:
    from loguru import logger

    from mwrc.cli import configure_logging
    from mwrc.runtime import RuntimeSettings

    config = AppConfig(token="t", log_rotation="1 KB", log_retention="1 day")
    paths = app_paths(tmp_path, tmp_path / "plugins")
    configure_logging(config, RuntimeSettings(), paths)
    try:
        sink = next(
            handler._sink
            for handler in logger._core.handlers.values()
            if hasattr(handler._sink, "_rotation_function")
        )
        assert sink._rotation_function is not None
        assert sink._retention_function is not None
        assert sink._rotation_function.func.__name__ == "rotation_size"
        assert sink._rotation_function.keywords["size_limit"] == 1000.0
        assert sink._retention_function.keywords["seconds"] == 86400.0
    finally:
        logger.remove()


def test_dry_run_never_imports_a_plugin(tmp_path: Path, capsys) -> None:
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    write_plugin(plugins, "Ghost")
    (plugins / "Ghost" / "server.py").write_text(
        "raise SystemExit('dry run must not import me')\n", encoding="utf-8"
    )
    config = tmp_path / "cfg.json"
    config.write_text('{"token": "t"}', encoding="utf-8")
    marker = tmp_path / "logs"
    assert run_cli("--config", str(config), "--dry-run", cwd=tmp_path, plugin_dir=plugins) == 0
    assert "dry run passed" in capsys.readouterr().out
    assert not marker.exists(), "--dry-run created a log directory"


def test_dry_run_reports_a_bad_manifest_without_loading(tmp_path: Path, capsys) -> None:
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    folder = write_plugin(plugins, "Broken")
    (folder / "manifest.json").write_text('{"name": ""}', encoding="utf-8")
    config = tmp_path / "cfg.json"
    config.write_text('{"token": "t"}', encoding="utf-8")
    assert run_cli("--config", str(config), "--dry-run", cwd=tmp_path, plugin_dir=plugins) == 1
    assert "dry run failed" in capsys.readouterr().out


def test_dry_run_reports_a_missing_dependency(tmp_path: Path, capsys) -> None:
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    folder = write_plugin(plugins, "Needy")
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    manifest["dependencies"] = ["Nowhere"]
    (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    config = tmp_path / "cfg.json"
    config.write_text('{"token": "t"}', encoding="utf-8")
    assert run_cli("--config", str(config), "--dry-run", cwd=tmp_path, plugin_dir=plugins) == 1
    assert "Nowhere" in capsys.readouterr().out


def test_config_json_sets_paths_logging_and_hotreload(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("MWRC_PLUGIN_DIR", raising=False)
    monkeypatch.delenv("MWRC_LOG_DIR", raising=False)
    plugins = tmp_path / "custom-plugins"
    plugins.mkdir()
    logs = tmp_path / "custom-logs"
    config = tmp_path / "cfg.json"
    config.write_text(
        json.dumps(
            {
                "token": "t",
                "plugin_dir": str(plugins),
                "log_dir": str(logs),
                "log_to_file": False,
                "log_level": "DEBUG",
                "hotreload_enabled": False,
                "hotreload_debounce_ms": 25,
            }
        ),
        encoding="utf-8",
    )
    assert run_cli("--config", str(config), "--check", cwd=tmp_path) == 0
    context = get_context()
    assert context.paths.plugin_dir == plugins.resolve()
    assert context.paths.log_dir == logs.resolve()
    assert context.hotreload_enabled is False
    assert context.config.hotreload_debounce_ms == 25
    assert context.config.log_level == "DEBUG"
    assert context.config.log_to_file is False


def test_env_paths_override_config_json(tmp_path: Path, monkeypatch) -> None:
    env_plugins = tmp_path / "env-plugins"
    env_plugins.mkdir()
    env_logs = tmp_path / "env-logs"
    config = tmp_path / "cfg.json"
    config.write_text(
        json.dumps(
            {
                "token": "t",
                "plugin_dir": str(tmp_path / "config-plugins"),
                "log_dir": str(tmp_path / "config-logs"),
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("MWRC_PLUGIN_DIR", str(env_plugins))
    monkeypatch.setenv("MWRC_LOG_DIR", str(env_logs))
    assert run_cli("--config", str(config), "--check", cwd=tmp_path) == 0
    context = get_context()
    assert context.paths.plugin_dir == env_plugins.resolve()
    assert context.paths.log_dir == env_logs.resolve()


def test_dry_run_uses_plugin_dir_from_config(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.delenv("MWRC_PLUGIN_DIR", raising=False)
    plugins = tmp_path / "configured-plugins"
    plugins.mkdir()
    folder = write_plugin(plugins, "Broken")
    (folder / "manifest.json").write_text('{"name": ""}', encoding="utf-8")
    config = tmp_path / "cfg.json"
    config.write_text(json.dumps({"token": "t", "plugin_dir": str(plugins)}), encoding="utf-8")
    assert run_cli("--config", str(config), "--dry-run", cwd=tmp_path) == 1
    assert "Broken" in capsys.readouterr().out
