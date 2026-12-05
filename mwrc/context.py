from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from loguru import logger

from mwrc.bus import Bus
from mwrc.config import AppConfig
from mwrc.paths import AppPaths

if TYPE_CHECKING:
    from mwrc.client_plugins import ClientPluginManager
    from mwrc.hotreload import HotReload
    from mwrc.pluginmgr import PluginManager


@dataclass
class AppContext:
    config: AppConfig
    paths: AppPaths
    bus: Bus = field(default_factory=Bus)
    plugins: PluginManager | None = None
    client_plugins: ClientPluginManager | None = None
    hotreload: HotReload | None = None
    state: dict[str, Any] = field(default_factory=dict)
    active_client: Any = None
    shutdown: asyncio.Event = field(default_factory=asyncio.Event)
    host_loop: asyncio.AbstractEventLoop | None = None
    commands: dict[str, Any] = field(default_factory=dict)
    events: list[Any] = field(default_factory=list)
    hotreload_enabled: bool = True
    client_path_prefix: str = ""
    started_at: float = field(default_factory=time.monotonic)

    @property
    def client_connected(self) -> bool:
        return self.active_client is not None

    def require_plugins(self) -> PluginManager:
        if self.plugins is None:
            raise RuntimeError("plugin manager is not attached to the context")
        return self.plugins

    def require_hotreload(self) -> HotReload:
        if self.hotreload is None:
            raise RuntimeError("hot reload is not attached to the context")
        return self.hotreload


_context: AppContext | None = None


def init_context(config: AppConfig, paths: AppPaths) -> AppContext:
    global _context
    _context = AppContext(config=config, paths=paths)
    return _context


def get_context() -> AppContext:
    if _context is None:
        raise RuntimeError("AppContext not initialized; call init_context() first")
    return _context


def reset_context() -> None:
    global _context
    _context = None
    logger.debug("AppContext reset")
