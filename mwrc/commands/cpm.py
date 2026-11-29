from __future__ import annotations

from typing import TYPE_CHECKING

from loguru import logger

from mwrc.commands.base import BaseCommand

if TYPE_CHECKING:
    from mwrc.context import AppContext

SUBCOMMANDS = ("load", "unload", "reload", "enable", "disable", "list")


class ClientPluginMgrCommand(BaseCommand):
    command = "cpm"
    usage = "/cpm <load|unload|reload|enable|disable|list> [name]"
    description = "manage client plugins"

    async def handle(self, text: str, context: AppContext) -> None:
        action, _, name = text.strip().partition(" ")
        manager = context.client_plugins
        if manager is None:
            logger.error("no client plugin manager attached")
            return
        name = name.strip()
        if action == "list":
            loaded = sorted(manager.loaded_names)
            if not loaded:
                logger.info("no client plugins loaded")
                return
            for plugin_name in loaded:
                logger.info(f"  {plugin_name}")
            return
        if action not in SUBCOMMANDS:
            logger.warning(f"usage: {self.usage}")
            return
        if not name:
            logger.warning(f"usage: /cpm {action} <name>")
            return
        match action:
            case "load":
                await manager.load(name)
            case "unload":
                await manager.unload(name)
            case "reload":
                await manager.reload(name)
            case "enable":
                await manager.enable(name)
            case "disable":
                await manager.disable(name)
