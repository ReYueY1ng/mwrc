from __future__ import annotations

from typing import Any

from loguru import logger

from mwrc.events.base import BaseEvent

SYSTEM_UIN = 0
SOURCE_SYSTEM = 1
SOURCE_FRIEND = 3


class ChatEvent(BaseEvent):
    event = "chat"

    def handle(self, data: dict[str, Any]) -> None:
        uin = data.get("uin", 0)
        player = data.get("playername", "Unknown")
        message = data.get("message", "")
        source = data.get("msgtype", 0)
        if uin == SYSTEM_UIN or source == SOURCE_SYSTEM:
            logger.info(f"[Chat] {message}")
        elif source == SOURCE_FRIEND:
            logger.info(f"[Friend] {player} ({uin}): {message}")
        else:
            logger.info(f"[Chat] {player} ({uin}): {message}")
