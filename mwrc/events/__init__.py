from __future__ import annotations

from typing import TYPE_CHECKING

from loguru import logger

from mwrc.events.base import BaseEvent
from mwrc.events.chat import ChatEvent
from mwrc.events.init import InitEvent
from mwrc.events.list_plugins import ListPluginsEvent
from mwrc.events.print import PrintEvent
from mwrc.events.schema import EVENT_FIELDS, EVENT_KINDS

if TYPE_CHECKING:
    from mwrc.context import AppContext

BUILTIN_EVENTS: tuple[type[BaseEvent], ...] = (
    ChatEvent,
    InitEvent,
    PrintEvent,
    ListPluginsEvent,
)

assert tuple(instance.event for instance in BUILTIN_EVENTS) == EVENT_KINDS, (
    "events/schema.py and the registered handlers disagree"
)

__all__ = [
    "BUILTIN_EVENTS",
    "EVENT_FIELDS",
    "EVENT_KINDS",
    "register_builtin",
]


def register_builtin(context: AppContext) -> list[BaseEvent]:
    events: list[BaseEvent] = []
    for event_type in BUILTIN_EVENTS:
        instance = event_type(context)
        instance.load()
        events.append(instance)
    context.events.extend(events)
    logger.debug(f"registered {len(events)} built-in events")
    return events
