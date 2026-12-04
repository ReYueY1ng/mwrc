from __future__ import annotations

import os
from pathlib import Path

from loguru import logger

from mwrc.paths import AppPaths


def test_root_is_the_repo_above_the_package(monkeypatch) -> None:
    for name in ("MWRC_CONFIG", "MWRC_LOG_DIR", "MWRC_PLUGIN_DIR"):
        monkeypatch.delenv(name, raising=False)
    paths = AppPaths.from_env()
    assert paths.root == Path(__file__).resolve().parents[2]
    assert paths.config_file == paths.root / "config.json"
    assert paths.log_dir == paths.root / "logs"
    assert paths.plugin_dir == paths.root / "plugins"
    assert paths.state_file == paths.root / "pluginstate.json"


def test_state_file_is_gitignored() -> None:
    gitignore = Path(__file__).resolve().parents[2] / ".gitignore"
    entries = {line.strip() for line in gitignore.read_text(encoding="utf-8").splitlines()}
    assert "pluginstate.json" in entries


def test_plugin_dir_is_gitignored() -> None:
    gitignore = Path(__file__).resolve().parents[2] / ".gitignore"
    entries = {line.strip() for line in gitignore.read_text(encoding="utf-8").splitlines()}
    assert "/plugins/" in entries


def test_env_overrides(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("MWRC_CONFIG", str(tmp_path / "a.json"))
    monkeypatch.setenv("MWRC_LOG_DIR", "logs-here")
    monkeypatch.setenv("MWRC_PLUGIN_DIR", str(tmp_path / "plugins"))
    paths = AppPaths.from_env(root=tmp_path)
    assert paths.config_file == tmp_path / "a.json"
    assert paths.log_dir == tmp_path / "logs-here"
    assert paths.plugin_dir == tmp_path / "plugins"


def test_relative_override_resolves_against_root(tmp_path: Path) -> None:
    paths = AppPaths.from_env(root=tmp_path).with_overrides(config_file="conf/x.json")
    assert paths.config_file == tmp_path / "conf" / "x.json"


def test_missing_plugin_dir_warns_once_and_creates(tmp_path: Path) -> None:
    root = tmp_path / "r"
    root.mkdir()
    paths = AppPaths(
        root=root,
        config_file=root / "config.json",
        log_dir=root / "logs",
        plugin_dir=root / "plugins",
        state_file=root / "pluginstate.json",
    )
    messages: list[str] = []
    handler = logger.add(lambda m: messages.append(str(m)), level="WARNING")
    try:
        assert paths.ensure_dirs() is True
        assert paths.ensure_dirs() is False
    finally:
        logger.remove(handler)
    assert paths.plugin_dir.is_dir()
    assert paths.log_dir.is_dir()
    warnings = [m for m in messages if "plugin directory" in m]
    assert len(warnings) == 1, warnings


def test_existing_plugin_dir_stays_silent(tmp_path: Path) -> None:
    root = tmp_path / "r"
    (root / "plugins").mkdir(parents=True)
    paths = AppPaths(
        root=root,
        config_file=root / "config.json",
        log_dir=root / "logs",
        plugin_dir=root / "plugins",
        state_file=root / "pluginstate.json",
    )
    messages: list[str] = []
    handler = logger.add(lambda m: messages.append(str(m)), level="WARNING")
    try:
        assert paths.ensure_dirs() is False
    finally:
        logger.remove(handler)
    assert [m for m in messages if "plugin directory" in m] == []


def test_state_file_lives_at_root_not_in_plugin_dir(tmp_path: Path) -> None:
    paths = AppPaths(
        root=tmp_path,
        config_file=tmp_path / "config.json",
        log_dir=tmp_path / "logs",
        plugin_dir=tmp_path / "plugins",
        state_file=tmp_path / "pluginstate.json",
    )
    assert paths.state_file.parent == tmp_path
    assert not paths.state_file.is_relative_to(paths.plugin_dir)


def test_paths_without_env_default_to_the_repo_root(monkeypatch) -> None:
    for name in ("MWRC_CONFIG", "MWRC_LOG_DIR", "MWRC_PLUGIN_DIR"):
        monkeypatch.delenv(name, raising=False)
    paths = AppPaths.from_env()
    assert paths.plugin_dir == paths.root / "plugins"
    assert os.fspath(paths.config_file).endswith("config.json")
