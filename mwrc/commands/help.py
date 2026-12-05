from __future__ import annotations

from typing import TYPE_CHECKING

from mwrc.commands.base import BaseCommand

if TYPE_CHECKING:
    from mwrc.context import AppContext


class HelpCommand(BaseCommand):
    command = "help"
    usage = "/help [command]"
    description = "list the console commands, or show one command's usage"

    async def handle(self, text: str, context: AppContext) -> None:
        from loguru import logger

        registry = context.state.get("registry")
        if registry is None:
            logger.error("no command registry attached")
            return
        name = text.strip().lstrip("/")
        if name:
            command = registry.get(name)
            if command is None:
                logger.warning(f"unknown command /{name}")
                return
            logger.info(f"/{name}: {command.description}")
            if command.usage:
                logger.info(f"usage: {command.usage}")
            return
        for line in registry.help_lines():
            logger.info(line)
