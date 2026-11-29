from __future__ import annotations

from typing import TYPE_CHECKING

from loguru import logger

from mwrc.commands.base import BaseCommand

if TYPE_CHECKING:
    from mwrc.context import AppContext

SUBCOMMANDS = ("load", "unload", "reload", "enable", "disable", "list")
MANIFEST_SUBCOMMANDS = ("disableautoload", "enableautoload")


class PluginMgrCommand(BaseCommand):
    command = "pm"
    usage = "/pm <load|unload|reload|enable|disable|disableautoload|enableautoload|list> [name]"
    description = "manage server plugins"

    async def handle(self, text: str, context: AppContext) -> None:
        action, _, name = text.strip().partition(" ")
        manager = context.plugins
        if manager is None:
            logger.error("no plugin manager attached")
            return
        name = name.strip()
        if action == "list":
            rows = manager.describe()
            if not rows:
                logger.info("no server plugins loaded")
                return
            for plugin_name, enabled, detail in rows:
                logger.info(f"  {plugin_name} ({detail}) - {'enabled' if enabled else 'disabled'}")
            return
        if action not in SUBCOMMANDS + MANIFEST_SUBCOMMANDS:
            logger.warning(f"usage: {self.usage}")
            return
        if not name:
            logger.warning(f"usage: /pm {action} <name>")
            return
        match action:
            case "load":
                manager.load(name)
            case "unload":
                manager.unload(name)
            case "reload":
                manager.reload(name)
            case "enable":
                manager.set_enabled(name, True)
            case "disable":
                manager.set_enabled(name, False)
            case "disableautoload":
                manager.set_enabled(name, False)
            case "enableautoload":
                manager.set_enabled(name, True)
