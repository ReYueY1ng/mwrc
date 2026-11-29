from __future__ import annotations

import sys
from typing import Any

from loguru import logger

from mwrc.events.base import BaseEvent


class InitEvent(BaseEvent):
    event = "init"

    async def handle(self, data: dict[str, Any]) -> None:
        logger.info(f"[Init] uin: {data.get('uin', '?')}")
        client_os = str(data.get("os", ""))
        context = self.context
        if client_os and sys.platform != "win32" and not context.client_path_prefix:
            if "windows" in client_os.lower():
                context.client_path_prefix = "Z:/"
                logger.info("[Init] Windows client on a Linux server: client_path_prefix=Z:/")
        manager = self.context.client_plugins
        if manager is not None:
            await manager.load_all()
