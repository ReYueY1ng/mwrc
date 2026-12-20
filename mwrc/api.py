from __future__ import annotations

from inspect import isawaitable as _isawaitable
from typing import TYPE_CHECKING as _TYPE_CHECKING

from loguru import logger

from mwrc.commands.base import BaseCommand as _BaseCommand
from mwrc.pluginmgr import BasePlugin, _owner, subscribe, unsubscribe
from mwrc.server import ClientNotConnectedError, RequestCancelledError, RequestTimeoutError

if _TYPE_CHECKING:
    import asyncio
    from collections.abc import Callable
    from contextlib import AbstractContextManager
    from typing import Any

    from mwrc.commands.base import CommandRegistry
    from mwrc.context import AppContext

__all__ = [
    "BasePlugin",
    "ClientNotConnectedError",
    "CommandHandle",
    "RequestCancelledError",
    "RequestTimeoutError",
    "client_connected",
    "host_loop",
    "logger",
    "register_command",
    "send",
    "send_remote_event",
    "send_request",
    "subscribe",
    "suppress_hot_reload",
    "unsubscribe",
]


def client_connected() -> bool:
    """True when an interactive client is currently attached."""
    from mwrc.context import get_context

    return get_context().client_connected


def host_loop() -> asyncio.AbstractEventLoop:
    from mwrc.bus import bound_loop
    from mwrc.context import get_context

    context = get_context()
    return context.host_loop if context.host_loop is not None else bound_loop()


async def send(event_type: str, data: dict[str, Any]) -> None:
    from mwrc.context import get_context
    from mwrc.protocol import Envelope, encode, send_payload

    connection = get_context().active_client
    if connection is None:
        raise ClientNotConnectedError("client is not connected")
    await send_payload(connection, encode(Envelope(type=event_type, data=data)))


async def send_remote_event(event_type: str, data: dict[str, Any]) -> None:
    await send(event_type, data)


async def send_request(
    event_type: str, data: dict[str, Any], *, timeout_seconds: float = 5.0
) -> dict[str, Any]:
    """Send an envelope and return the reply the client sends with the same ``id``.

    The reply is the whole envelope, so a handler can read ``data`` and the type. A
    client that never answers raises ``RequestTimeoutError``; a disconnect raises
    ``RequestCancelledError`` rather than leaving the caller waiting.
    """
    from mwrc.context import get_context

    gateway = get_context().state.get("gateway")
    if gateway is None:
        raise RuntimeError(
            "no gateway on the context; send_request() needs the one the CLI builds at "
            "startup (context.state['gateway'])"
        )
    reply = await gateway.send_request(event_type, data, timeout_seconds=timeout_seconds)
    return {"type": reply.type, "id": reply.id, "data": reply.data}


class _FunctionCommand(_BaseCommand):
    """A console command backed by a plain function or coroutine function."""

    def __init__(
        self,
        name: str,
        handler: Callable[[str, AppContext], Any],
        usage: str,
        description: str,
    ) -> None:
        self.command = name
        self.usage = usage
        self.description = description
        self._handler = handler

    async def handle(self, text: str, context: AppContext) -> Any:
        result = self._handler(text, context)
        return await result if _isawaitable(result) else result


class CommandHandle:
    """What ``register_command`` hands back so a plugin can undo the registration."""

    def __init__(self, registry: CommandRegistry, name: str) -> None:
        self._registry = registry
        self._name = name

    def remove(self) -> bool:
        """Unregister the command; True when it was still registered."""
        removed = self._registry.unregister(self._name)
        owner = _owner.get()
        if owner is not None:
            subs = owner._ensure_subs()
            if self in subs:
                subs.remove(self)
        return removed


def register_command(
    name: str,
    handler: Callable[[str, AppContext], Any],
    *,
    usage: str = "",
    description: str = "",
) -> CommandHandle:
    """Register ``handler(text, context)`` as the console command ``/name``.

    The returned handle is appended to the current plugin's ``subs`` ledger, so
    unloading the plugin reclaims the command even when ``on_disable`` forgot to
    call ``remove()``. Calling ``remove()`` yourself is still fine and is what a
    plugin that keeps running without the command should do.
    """
    from mwrc.context import get_context

    context = get_context()
    registry = context.state.get("registry")
    if registry is None:
        raise RuntimeError(
            "no command registry on the context; register_command() needs the one the "
            "CLI builds at startup (context.state['registry'])"
        )
    owner = _owner.get()
    manifest = owner.manifest if owner is not None else None
    builtin = context.state.get("builtin_commands", ())
    if name in builtin and not (manifest is not None and manifest.allows("commands.override")):
        raise PermissionError(
            f"plugin {getattr(owner, 'name', '?')} may not override built-in command /{name} "
            "without the 'commands.override' permission in its manifest"
        )
    registry.register(_FunctionCommand(name, handler, usage, description))
    handle = CommandHandle(registry, name)
    if owner is not None:
        owner._ensure_subs().append(handle)
    return handle


def suppress_hot_reload() -> AbstractContextManager[None]:
    from contextlib import nullcontext

    from mwrc.context import get_context

    hotreload = get_context().hotreload
    return nullcontext() if hotreload is None else hotreload.suppress()


del _TYPE_CHECKING
globals().pop("annotations", None)
