import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from loguru import logger

Callback = Callable[[dict[str, Any]], Any]


@dataclass(frozen=True, slots=True)
class Handle:
    _token: int


class Bus:
    def __init__(self, host_loop: asyncio.AbstractEventLoop | None = None) -> None:
        self._handlers: dict[str, list[tuple[int, Callback]]] = {}
        self._next_token = 0
        self._host_loop = host_loop
        self._tasks: set[Any] = set()

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._host_loop = loop

    @property
    def host_loop(self) -> asyncio.AbstractEventLoop | None:
        return self._host_loop

    def subscribe(self, event: str, callback: Callback) -> Handle:
        self._next_token += 1
        handle = Handle(self._next_token)
        self._handlers.setdefault(event, []).append((handle._token, callback))
        return handle

    def unsubscribe(self, handle: Handle) -> None:
        for event, entries in self._handlers.items():
            remaining = [item for item in entries if item[0] != handle._token]
            if len(remaining) != len(entries):
                self._handlers[event] = remaining
                return

    def handler_names(self, event: str) -> tuple[str, ...]:
        return tuple(
            getattr(callback, "__name__", type(callback).__name__)
            for _, callback in self._handlers.get(event, ())
        )

    def subscriber_count(self, event: str) -> int:
        return len(self._handlers.get(event, ()))

    def publish(self, event: str, data: dict[str, Any]) -> None:
        try:
            running: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        loop = self._host_loop
        if loop is not None and running is not loop:
            loop.call_soon_threadsafe(self._dispatch, event, data, True)
            return
        self._dispatch(event, data, loop is not None and running is loop)

    def _dispatch(self, event: str, data: dict[str, Any], on_host_loop: bool = False) -> None:
        # The on-host-loop flag used to live on the instance, so two concurrent
        # publishes could read each other's value; it now travels with the call.
        for _, callback in tuple(self._handlers.get(event, ())):
            try:
                result = callback(data)
            except Exception:
                logger.exception(f"Bus: error in handler for '{event}'")
                continue
            if not asyncio.iscoroutine(result):
                continue
            if on_host_loop:
                task = asyncio.ensure_future(self._await(result, event))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
                continue
            if self._schedule_threadsafe(result, event) is None:
                result.close()

    def _schedule_threadsafe(self, coroutine: Any, event: str) -> Any:
        if self._host_loop is None or self._host_loop.is_closed():
            logger.error(f"Bus: async handler for '{event}' has no live host loop")
            return None
        future = asyncio.run_coroutine_threadsafe(self._await(coroutine, event), self._host_loop)
        self._tasks.add(future)
        future.add_done_callback(self._tasks.discard)
        return future

    async def _await(self, awaitable: Any, event: str) -> None:
        try:
            await awaitable
        except Exception:
            logger.exception(f"Bus: unhandled exception in async handler for '{event}'")


def running_loop() -> asyncio.AbstractEventLoop:
    return asyncio.get_running_loop()


def bound_loop() -> asyncio.AbstractEventLoop:
    """The running loop; raises a clear error when called with none.

    ``asyncio.get_event_loop()`` is deprecated since 3.10 and raises from 3.12 on
    when no loop is set, so it cannot serve as a plugin's fallback.
    """
    try:
        return asyncio.get_running_loop()
    except RuntimeError as exc:
        raise RuntimeError(
            "no running event loop; call host_loop() from the server's loop or read "
            "context.host_loop (bound once Gateway.start() runs)"
        ) from exc
