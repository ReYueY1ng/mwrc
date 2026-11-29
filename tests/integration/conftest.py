from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from serverkit import ALLOWED_ORIGIN, TOKEN, Capture

from mwrc.config import AppConfig
from mwrc.context import AppContext, init_context, reset_context
from mwrc.paths import AppPaths
from mwrc.server import Gateway


@pytest.fixture
def gateway_context(tmp_path: Path) -> Iterator[tuple[AppContext, Capture]]:
    reset_context()
    root = tmp_path / "root"
    root.mkdir()
    paths = AppPaths(
        root=root,
        config_file=root / "config.json",
        log_dir=root / "logs",
        plugin_dir=root / "plugins",
        state_file=root / "pluginstate.json",
    )
    config = AppConfig(
        host="127.0.0.1",
        port=0,
        token=TOKEN,
        allowed_origins=[ALLOWED_ORIGIN],
        max_message_bytes=4096,
    )
    context = init_context(config, paths)
    seen: Capture = Capture()
    context.bus.subscribe("chat", lambda data: seen.append(dict(data)))
    yield context, seen
    reset_context()


@pytest.fixture
def gateway(gateway_context: tuple[AppContext, Capture]) -> Iterator[Gateway]:
    yield Gateway(gateway_context[0])
