from __future__ import annotations

from typing import TYPE_CHECKING

from loguru import logger

from mwrc.commands.base import BaseCommand
from mwrc.commands.cpm import ClientPluginMgrCommand
from mwrc.commands.dump import DumpCommand
from mwrc.commands.help import HelpCommand
from mwrc.commands.loadstring import LoadStringCommand
from mwrc.commands.pm import PluginMgrCommand
from mwrc.commands.reloadconfig import ReloadConfigCommand
from mwrc.commands.say import SayCommand
from mwrc.commands.showmsg import ShowMsgCommand
from mwrc.commands.status import StatusCommand
from mwrc.commands.stop import StopCommand

if TYPE_CHECKING:
    from mwrc.context import AppContext

BUILTIN_COMMANDS: tuple[type[BaseCommand], ...] = (
    SayCommand,
    LoadStringCommand,
    ShowMsgCommand,
    StopCommand,
    PluginMgrCommand,
    ClientPluginMgrCommand,
    DumpCommand,
    HelpCommand,
    StatusCommand,
    ReloadConfigCommand,
)


def register_builtin(registry: object, context: AppContext) -> None:
    for command_type in BUILTIN_COMMANDS:
        command = command_type()
        try:
            registry.register(command)
        except Exception:
            logger.exception(f"could not register /{command_type.command}")
    logger.debug(f"registered {len(BUILTIN_COMMANDS)} built-in commands")
