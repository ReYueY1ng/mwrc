from __future__ import annotations

from typing import TYPE_CHECKING as _TYPE_CHECKING

from loguru import logger

from mwrc.pluginmgr import BasePlugin, subscribe, unsubscribe
from mwrc.server import ClientNotConnectedError

if _TYPE_CHECKING:
    import asyncio
    from contextlib import AbstractContextManager
    from typing import Any

__all__ = [
    "BasePlugin",
    "ClientNotConnectedError",
    "client_connected",
    "host_loop",
    "logger",
    "send",
    "send_remote_event",
    "subscribe",
    "suppress_hot_reload",
    "unsubscribe",
]


def client_connected() -> bool:
    """True when an interactive client is currently attached."""
    from mwrc.context import get_context

    return get_context().active_client is not None


def host_loop() -> asyncio.AbstractEventLoop:
    from mwrc.bus import bound_loop
    from mwrc.context import get_context

    context = get_context()
    return context.host_loop if context.host_loop is not None else bound_loop()


async def send(event_type: str, data: dict[str, Any]) -> None:
    from mwrc.context import get_context
    from mwrc.protocol import Envelope, encode

    connection = get_context().active_client
    if connection is None:
        raise ClientNotConnectedError("client is not connected")
    await connection.send(encode(Envelope(type=event_type, data=data)))


async def send_remote_event(event_type: str, data: dict[str, Any]) -> None:
    await send(event_type, data)


def suppress_hot_reload() -> AbstractContextManager[None]:
    from contextlib import nullcontext

    from mwrc.context import get_context

    hotreload = get_context().hotreload
    return nullcontext() if hotreload is None else hotreload.suppress()


del _TYPE_CHECKING
globals().pop("annotations", None)
