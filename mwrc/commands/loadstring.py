from __future__ import annotations

from typing import TYPE_CHECKING

from loguru import logger

from mwrc.commands.base import BaseCommand
from mwrc.protocol import Envelope, encode, send_payload

if TYPE_CHECKING:
    from mwrc.context import AppContext


class LoadStringCommand(BaseCommand):
    command = "loadstring"
    usage = "/loadstring [-q] <lua>"
    description = "execute Lua on the client (-q suppresses the echoed result)"

    async def handle(self, text: str, context: AppContext) -> None:
        quiet = False
        body = text.strip()
        if body.startswith("-q "):
            quiet = True
            body = body[3:].strip()
        elif body == "-q":
            body = ""
        if not body:
            logger.warning(f"usage: {self.usage}")
            return
        connection = context.active_client
        if connection is None:
            logger.error("client is not connected")
            return
        await send_payload(
            connection,
            encode(Envelope(type="loadstring", data={"message": body, "noprint": quiet})),
        )
