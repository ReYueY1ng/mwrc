from __future__ import annotations

from typing import Any

from loguru import logger

from mwrc.events.base import BaseEvent


class ListPluginsEvent(BaseEvent):
    event = "ListPlugins"

    def handle(self, data: dict[str, Any]) -> None:
        plugins = data.get("plugins")
        self.context.state["client_plugins"] = plugins
        logger.info(f"[ClientPluginMgr] plugins: {plugins}")
