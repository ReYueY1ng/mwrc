from __future__ import annotations

from typing import TYPE_CHECKING

from mwrc.commands.base import BaseCommand

if TYPE_CHECKING:
    from mwrc.context import AppContext


class StopCommand(BaseCommand):
    command = "stop"
    usage = "/stop"
    description = "stop the console and release the port"

    async def handle(self, text: str, context: AppContext) -> None:
        context.shutdown.set()
