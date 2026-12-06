from __future__ import annotations

import asyncio
import sys
from typing import TYPE_CHECKING, Any

from loguru import logger

if TYPE_CHECKING:
    from mwrc.commands.base import CommandRegistry
    from mwrc.context import AppContext

PROMPT = "> "


class CommandCompleter:
    """Complete a leading ``/name`` from the registry the session already drives.

    prompt_toolkit only needs ``get_completions(document, complete_event)``; keeping
    the class this small means the session has no dependency on the console's
    internals and the completer can be tested without a terminal.
    """

    def __init__(self, registry: CommandRegistry) -> None:
        self._registry = registry

    def get_completions(self, document: Any, _complete_event: Any) -> Any:
        text = document.text_before_cursor
        if not text.startswith("/") or " " in text:
            return
        from prompt_toolkit.completion import Completion

        start = -len(text)
        for name in self._registry.names():
            command = f"/{name}"
            if command.startswith(text):
                yield Completion(command, start_position=start, display=command)


def _retrieve_exception(future: asyncio.Future[Any]) -> None:
    """Mark a finished prompt task's exception as retrieved.

    A Ctrl-C that lands while the prompt is running sets ``KeyboardInterrupt`` on
    this task and then unwinds the loop before ``_read_one`` can look at the
    result, so without this the exception is never retrieved and asyncio prints
    "Task exception was never retrieved" at interpreter exit.
    """
    if not future.cancelled():
        future.exception()


class Console:
    def __init__(
        self,
        context: AppContext,
        registry: CommandRegistry,
        session: Any = None,
    ) -> None:
        self._context = context
        self._registry = registry
        self.session = session

    def _build_session(self) -> Any:
        from prompt_toolkit import PromptSession
        from prompt_toolkit.history import InMemoryHistory

        return PromptSession(
            history=InMemoryHistory(),
            completer=CommandCompleter(self._registry),
            complete_while_typing=False,
        )

    async def run(self) -> None:
        if self.session is None and not sys.stdin.isatty():
            logger.info("stdin is not a terminal; console commands are disabled")
            await self._context.shutdown.wait()
            return
        session = self.session if self.session is not None else self._build_session()
        stop = asyncio.ensure_future(self._context.shutdown.wait())
        try:
            while not self._context.shutdown.is_set():
                if not await self._read_one(session, stop):
                    break
        finally:
            stop.cancel()
            await asyncio.gather(stop, return_exceptions=True)

    async def _read_one(self, session: Any, stop: asyncio.Future[Any]) -> bool:
        reading = asyncio.ensure_future(session.prompt_async(PROMPT))
        reading.add_done_callback(_retrieve_exception)
        done, _ = await asyncio.wait({reading, stop}, return_when=asyncio.FIRST_COMPLETED)
        if stop in done:
            reading.cancel()
            await asyncio.gather(reading, return_exceptions=True)
            return False
        try:
            line = reading.result()
        except (EOFError, KeyboardInterrupt):
            logger.info("end of console input")
            return False
        line = (line or "").strip()
        if line:
            await self._dispatch(line)
        return True

    async def _dispatch(self, line: str) -> None:
        try:
            await self._registry.dispatch(line, self._context)
        except Exception:
            logger.exception(f"command failed: {line}")
