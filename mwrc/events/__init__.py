from __future__ import annotations

from typing import TYPE_CHECKING

from loguru import logger

from mwrc.events.base import BaseEvent
from mwrc.events.chat import ChatEvent
from mwrc.events.init import InitEvent
from mwrc.events.list_plugins import ListPluginsEvent
from mwrc.events.print import PrintEvent

if TYPE_CHECKING:
    from mwrc.context import AppContext

BUILTIN_EVENTS: tuple[type[BaseEvent], ...] = (
    ChatEvent,
    InitEvent,
    PrintEvent,
    ListPluginsEvent,
)


def register_builtin(context: AppContext) -> list[BaseEvent]:
    events: list[BaseEvent] = []
    for event_type in BUILTIN_EVENTS:
        instance = event_type(context)
        instance.load()
        events.append(instance)
    context.events.extend(events)
    logger.debug(f"registered {len(events)} built-in events")
    return events
