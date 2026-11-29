from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from mwrc.config import AppConfig
from mwrc.context import AppContext, init_context, reset_context
from mwrc.paths import AppPaths


@pytest.fixture(autouse=True)
def isolate_plugin_dir(tmp_path_factory: pytest.TempPathFactory, monkeypatch) -> None:
    """Keep every test's plugin dir out of the checkout so a suite run never writes there."""
    monkeypatch.setenv("MWRC_PLUGIN_DIR", str(tmp_path_factory.mktemp("sink-plugins")))
    monkeypatch.setenv("MWRC_LOG_DIR", str(tmp_path_factory.mktemp("sink-logs")))


@pytest.fixture
def paths(tmp_path: Path) -> AppPaths:
    root = tmp_path / "root"
    root.mkdir()
    return AppPaths(
        root=root,
        config_file=root / "config.json",
        log_dir=root / "logs",
        plugin_dir=root / "plugins",
        state_file=root / "pluginstate.json",
    )


@pytest.fixture
def context(paths: AppPaths) -> Iterator[AppContext]:
    reset_context()
    created = init_context(AppConfig(token="test-token", port=0), paths)
    yield created
    reset_context()
