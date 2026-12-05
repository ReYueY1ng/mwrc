from __future__ import annotations

import time
from typing import Any

from loguru import logger

from mwrc.events.base import BaseEvent

VALID_LEVELS = {"TRACE", "DEBUG", "INFO", "SUCCESS", "WARNING", "ERROR", "CRITICAL"}

# A missing chunk would otherwise hold memory for the life of the process. The game
# only ever re-sends a chunk batch after a reconnect, so a pending tag that has not
# been completed for this long is dropped instead of kept forever.
PENDING_TTL_SECONDS = 60.0
MAX_PENDING_TAGS = 64


class PrintEvent(BaseEvent):
    event = "print"

    def __init__(self, context: Any) -> None:
        super().__init__(context)
        self._pending: dict[str, dict[str, Any]] = {}

    def handle(self, data: dict[str, Any]) -> None:
        message = self._assemble(data)
        if message is None:
            return
        logger.log(_level(data.get("level")), f"[{data.get('tag', '?')}] {message}")

    def _assemble(self, data: dict[str, Any]) -> str | None:
        self._expire()
        chunk = data.get("chunk")
        tag = str(data.get("tag", "?"))
        if not isinstance(chunk, dict):
            # A complete, unchunked message is the end of that logical stream: any
            # half-assembled chunks with the same tag are stale and would otherwise
            # splice themselves onto the next message.
            self._pending.pop(tag, None)
            return str(data.get("message", ""))
        index = _to_int(chunk.get("index"))
        total = _to_int(chunk.get("total"))
        if index is None or total is None or total < 1 or index < 0 or index > total:
            logger.warning(f"[print] ignoring malformed chunk for tag {tag!r}: {chunk!r}")
            return None
        entry = self._pending.get(tag)
        if entry is None:
            if len(self._pending) >= MAX_PENDING_TAGS:
                oldest = min(self._pending, key=lambda key: self._pending[key]["since"])
                self._pending.pop(oldest, None)
            entry = {"since": time.monotonic(), "slots": {}}
            self._pending[tag] = entry
        entry["slots"][index] = str(data.get("message", ""))
        if len(entry["slots"]) < total:
            return None
        del self._pending[tag]
        slots = entry["slots"]
        if all(position in slots for position in range(total)):
            return "".join(slots[position] for position in range(total))
        if all(position in slots for position in range(1, total + 1)):
            return "".join(slots[position] for position in range(1, total + 1))
        logger.warning(
            f"[print] chunk set for tag {tag!r} is inconsistent (total={total}, "
            f"indices={sorted(slots)}); dropping it"
        )
        return None

    def _expire(self) -> None:
        cutoff = time.monotonic() - PENDING_TTL_SECONDS
        for tag in [key for key, entry in self._pending.items() if entry["since"] < cutoff]:
            del self._pending[tag]


def _to_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _level(raw: Any) -> str:
    level = str(raw).upper() if raw is not None else "INFO"
    return level if level in VALID_LEVELS else "INFO"
