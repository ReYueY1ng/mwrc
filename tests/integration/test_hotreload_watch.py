from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import pytest


def write_plugin(root: Path, name: str = "Live") -> Path:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "manifest.json").write_text(
        json.dumps({"name": name, "type": "server", "enabled": True}), encoding="utf-8"
    )
    (folder / "server.py").write_text(
        "from mwrc.api import BasePlugin\n\n\nclass LivePlugin(BasePlugin):\n"
        "    def on_enable(self) -> None:\n        self.built = 1\n",
        encoding="utf-8",
    )
    return folder


async def wait_for(predicate, limit: float = 15.0) -> None:
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.05)
    pytest.fail("condition never became true")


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
    await asyncio.sleep(0.5)
    write_plugin(paths.plugin_dir)
    await wait_for(lambda: "Live" in context.require_plugins().loaded)
    before = context.require_plugins().loaded["Live"]
    folder = paths.plugin_dir / "Live"
    await asyncio.sleep(0.7)
    (folder / "server.py").write_text(
        "from mwrc.api import BasePlugin\n\n\nclass LivePlugin(BasePlugin):\n"
        "    def on_enable(self) -> None:\n        self.built = 2\n",
        encoding="utf-8",
    )
    await wait_for(lambda: context.require_plugins().loaded.get("Live") is not before)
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
