from __future__ import annotations

from typing import TYPE_CHECKING

from loguru import logger

from mwrc.commands.base import BaseCommand
from mwrc.protocol import Envelope, encode, send_payload

if TYPE_CHECKING:
    from mwrc.context import AppContext


class SayCommand(BaseCommand):
    command = "say"
    usage = "/say <message>"
    description = "send a chat message as the player"

    async def handle(self, text: str, context: AppContext) -> None:
        if not text.strip():
            logger.warning(f"usage: {self.usage}")
            return
        connection = context.active_client
        if connection is None:
            logger.error("client is not connected")
            return
        expression = f'return ClientCurGame:sendChat("{_escape_lua_string(text)}")'
        await send_payload(
            connection,
            encode(Envelope(type="loadstring", data={"message": expression, "noprint": True})),
        )


def _escape_lua_string(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return (
        escaped.replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t").replace("\0", "\\0")
    )
