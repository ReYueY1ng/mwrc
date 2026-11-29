from __future__ import annotations

from typing import TYPE_CHECKING

from loguru import logger

from mwrc.commands.base import BaseCommand
from mwrc.protocol import Envelope, encode

if TYPE_CHECKING:
    from mwrc.context import AppContext


class ShowMsgCommand(BaseCommand):
    command = "showmsg"
    usage = "/showmsg <message>"
    description = "show a message in the in-game chat"

    async def handle(self, text: str, context: AppContext) -> None:
        if not text.strip():
            logger.warning(f"usage: {self.usage}")
            return
        connection = context.active_client
        if connection is None:
            logger.error("client is not connected")
            return
        await connection.send(encode(Envelope(type="showmsg", data={"message": text})))
