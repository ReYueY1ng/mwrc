from __future__ import annotations

import time
from typing import TYPE_CHECKING

from loguru import logger

from mwrc.commands.base import BaseCommand

if TYPE_CHECKING:
    from mwrc.context import AppContext


def _latency(context: AppContext) -> str:
    gateway = context.state.get("gateway")
    value = getattr(gateway, "last_latency_ms", None)
    if value is None:
        return "unknown (waiting for the next heartbeat)" if context.client_connected else "n/a"
    return f"{value:.1f} ms"


class StatusCommand(BaseCommand):
    command = "status"
    usage = "/status"
    description = "show connection, uptime, latency, plugins, listen address and redacted token"

    async def handle(self, text: str, context: AppContext) -> None:
        config = context.config
        uptime = time.monotonic() - context.started_at
        hours, remainder = divmod(int(uptime), 3600)
        minutes, seconds = divmod(remainder, 60)
        plugins = context.plugins
        server_loaded = len(plugins.loaded) if plugins is not None else 0
        server_enabled = (
            sum(1 for plugin in plugins.loaded.values() if plugin.enabled)
            if plugins is not None
            else 0
        )
        client_plugins = context.client_plugins
        client_loaded = len(client_plugins.loaded_names) if client_plugins is not None else 0
        logger.info(f"client: {'connected' if context.client_connected else 'disconnected'}")
        logger.info(f"listen: ws://{config.host}:{config.port}")
        logger.info(f"uptime: {hours:02d}:{minutes:02d}:{seconds:02d}")
        logger.info(f"latency: {_latency(context)}")
        logger.info(
            f"plugins: server {server_enabled}/{server_loaded} enabled, client {client_loaded}"
        )
        logger.info(f"token: {config.redacted_token() or '(empty)'}")
