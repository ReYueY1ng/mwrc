from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import pytest

from mwrc.hotreload import DEBOUNCE_MS

RELOAD_GRACE = 2.0


def write_plugin(root: Path, name: str = "Live") -> Path:
    folder = root / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "manifest.json").write_text(
        json.dumps({"name": name, "type": "server", "enabled": True}), encoding="utf-8"
    )
    (folder / "server.py").write_text(
        "from mwrc.api import BasePlugin\n\n\nclass LivePlugin(BasePlugin):\n"
        "    def on_enable(self) -> None:\n        self.built = 1\n",
        encoding="utf-8",
    )
    return folder


async def wait_until_quiet(watcher, name: str) -> None:
    """Block until the debounce window for `name` has provably closed."""
    deadline = time.monotonic() + 15.0
    while time.monotonic() < deadline:
        if watcher.quiet_for_ms(name) >= DEBOUNCE_MS:
            return
        await asyncio.sleep(0.05)
    pytest.fail("debounce window never closed")


async def write_until_honoured(watcher, name: str, write, seen, limit: float = 15.0) -> None:
    """Write a plugin change until the watcher honours it.

    `awatch` installs its watches from a background thread, so a write that lands
    before that finishes is not a change watchfiles can report, and
    `_should_debounce` drops a change delivered less than DEBOUNCE_MS after an
    accepted one. Neither is a signal the test can wait on, so a write is only
    trusted once `seen()` reports it was acted on.
    """
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        await wait_until_quiet(watcher, name)
        write()
        attempt_end = time.monotonic() + RELOAD_GRACE
        while time.monotonic() < attempt_end:
            if seen():
                return
            await asyncio.sleep(0.02)
    pytest.fail(f"hot reload never honoured a write to {name}")


async def test_hot_reload_task_picks_up_a_new_plugin_and_stops(paths) -> None:
    from mwrc.config import AppConfig
    from mwrc.context import get_context, init_context
    from mwrc.hotreload import HotReload
    from mwrc.pluginmgr import PluginManager

    paths.plugin_dir.mkdir(parents=True)
    context = init_context(AppConfig(token="t", port=0), paths)
    context.hotreload_enabled = True
    assert context is get_context()
    context.plugins = PluginManager(context)
    watcher = HotReload(context)
    context.hotreload = watcher
    await watcher.start()
    assert watcher.running
    await write_until_honoured(
        watcher,
        "Live",
        lambda: write_plugin(paths.plugin_dir),
        lambda: "Live" in context.require_plugins().loaded,
    )
    before = context.require_plugins().loaded["Live"]
    folder = paths.plugin_dir / "Live"

    def rewrite() -> None:
        (folder / "server.py").write_text(
            "from mwrc.api import BasePlugin\n\n\nclass LivePlugin(BasePlugin):\n"
            "    def on_enable(self) -> None:\n        self.built = 2\n",
            encoding="utf-8",
        )

    await write_until_honoured(
        watcher,
        "Live",
        rewrite,
        lambda: context.require_plugins().loaded.get("Live") is not before,
    )
    await watcher.stop()
    assert not watcher.running


async def test_hot_reload_is_disabled_by_config(paths) -> None:
    from mwrc.config import AppConfig
    from mwrc.context import init_context
    from mwrc.hotreload import HotReload

    context = init_context(AppConfig(token="t", port=0), paths)
    context.hotreload_enabled = False
    watcher = HotReload(context)
    await watcher.start()
    assert not watcher.running
    await watcher.stop()
