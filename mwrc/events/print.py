from __future__ import annotations

from typing import Any

from loguru import logger

from mwrc.events.base import BaseEvent

VALID_LEVELS = {"TRACE", "DEBUG", "INFO", "SUCCESS", "WARNING", "ERROR", "CRITICAL"}


class PrintEvent(BaseEvent):
    event = "print"

    def __init__(self, context: Any) -> None:
        super().__init__(context)
        self._pending: dict[str, dict[int, str]] = {}

    def handle(self, data: dict[str, Any]) -> None:
        message = self._assemble(data)
        if message is None:
            return
        logger.log(_level(data.get("level")), f"[{data.get('tag', '?')}] {message}")

    def _assemble(self, data: dict[str, Any]) -> str | None:
        chunk = data.get("chunk")
        if not isinstance(chunk, dict):
            return str(data.get("message", ""))
        tag = str(data.get("tag", "?"))
        index = int(chunk.get("index", 0))
        total = int(chunk.get("total", 1))
        slots = self._pending.setdefault(tag, {})
        slots[index] = str(data.get("message", ""))
        if len(slots) < total:
            return None
        del self._pending[tag]
        return "".join(slots.get(position, "") for position in range(total))


def _level(raw: Any) -> str:
    level = str(raw).upper() if raw is not None else "INFO"
    return level if level in VALID_LEVELS else "INFO"
