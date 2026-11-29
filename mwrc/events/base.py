from __future__ import annotations

import asyncio
import inspect
from typing import TYPE_CHECKING, Any

from loguru import logger

from mwrc.bus import Handle

if TYPE_CHECKING:
    from mwrc.context import AppContext


class BaseEvent:
    event: str = ""

    def __init__(self, context: AppContext) -> None:
        self.context = context
        self.subscription: Handle | None = None
        self._tasks: set[asyncio.Future[Any]] = set()

    def load(self) -> Handle:
        self.subscription = self.context.bus.subscribe(self.event, self.dispatch)
        return self.subscription

    def unload(self) -> None:
        if self.subscription is not None:
            self.context.bus.unsubscribe(self.subscription)
            self.subscription = None

    def dispatch(self, data: dict[str, Any]) -> None:
        result = self.handle(data)
        if inspect.isawaitable(result):
            task = asyncio.ensure_future(result)
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    def handle(self, data: dict[str, Any]) -> Any:
        logger.debug(f"[{self.event}] {data}")
