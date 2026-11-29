from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from loguru import logger

if TYPE_CHECKING:
    from mwrc.context import AppContext

Handler = Callable[[str, "AppContext"], Any]


class CommandError(Exception):
    pass


class BaseCommand:
    command: str = ""
    usage: str = ""
    description: str = ""

    async def handle(self, text: str, context: AppContext) -> Any:
        raise NotImplementedError


class CommandRegistry:
    def __init__(self) -> None:
        self._commands: dict[str, BaseCommand] = {}

    def register(self, command: BaseCommand) -> None:
        if not command.command:
            raise CommandError(f"{type(command).__name__} has no command name")
        self._commands[command.command] = command

    def unregister(self, name: str) -> bool:
        return self._commands.pop(name, None) is not None

    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._commands))

    def get(self, name: str) -> BaseCommand | None:
        return self._commands.get(name)

    def help_lines(self) -> list[str]:
        return [f"/{name}: {self._commands[name].description}" for name in self.names()]

    async def dispatch(self, line: str, context: AppContext) -> bool:
        text = line.strip()
        if not text.startswith("/"):
            return False
        name, _, rest = text[1:].partition(" ")
        command = self._commands.get(name)
        if command is None:
            logger.warning(f"unknown command /{name}; {len(self._commands)} commands available")
            return False
        result = command.handle(rest, context)
        if inspect.isawaitable(result):
            await result
        return True
