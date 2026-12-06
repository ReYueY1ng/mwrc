"""One declaration per built-in event, used as the schema of record.

``EVENT_KINDS``, the ``--check`` coverage test and the protocol document all read
from here, so adding an event (or a field) is one edit instead of three drifting
copies. The values describe what the server hands to a subscriber, not the wire
envelope: ``print`` arrives chunked, and ``chat`` carries the game's own keys.
"""

from __future__ import annotations

from typing import Final, TypedDict


class EventField(TypedDict, total=False):
    type: str
    required: bool
    description: str


EVENT_FIELDS: Final[dict[str, EventField]] = {
    "chat": {
        "type": "object",
        "required": True,
        "description": "a game chat line; uin/playername/message/msgtype",
    },
    "init": {
        "type": "object",
        "required": True,
        "description": "client ready; uin, optional os",
    },
    "print": {
        "type": "object",
        "required": True,
        "description": "game-side output; tag/level/message, optional chunk",
    },
    "ListPlugins": {
        "type": "object",
        "description": "client plugin table, plugin name -> enabled",
    },
}

EVENT_KINDS: Final[tuple[str, ...]] = tuple(EVENT_FIELDS)

__all__ = ["EVENT_FIELDS", "EVENT_KINDS", "EventField"]
