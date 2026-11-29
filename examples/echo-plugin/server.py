"""EchoPlugin, server half: take a chat line, ask the client to echo it back.

The flow this file demonstrates end to end:

    chat (uplink)  ->  EchoRequest (downlink)  ->  EchoReply (uplink, logged)

Everything it touches is public API from ``mwrc.api``: the plugin is a
``BasePlugin`` subclass, both subscriptions are made with ``subscribe``, the
downlink goes out through ``send_remote_event``, and the log lines come from the
injected ``logger``. Nothing here imports a private module or reads a private
attribute, which is the point of the example.
"""

from __future__ import annotations

from typing import Any

from mwrc.api import (
    BasePlugin,
    client_connected,
    logger,
    send_remote_event,
    subscribe,
    unsubscribe,
)

# The two plugin-private message types. They are not part of the protocol
# contract in docs/PROTOCOL.md; an envelope may carry any ``type``, and the
# server publishes each one on the bus under that same name.
REQUEST_TYPE = "EchoRequest"
REPLY_TYPE = "EchoReply"


class EchoPlugin(BasePlugin):
    """Round-trip one chat line through the game client and log the answer."""

    def on_enable(self) -> None:
        # Subscribe here rather than in on_load: on_load also runs for a
        # disabled plugin, and a disabled plugin should hold no subscriptions.
        subscribe("chat", self.on_chat)
        subscribe(REPLY_TYPE, self.on_reply)
        logger.info(f"[EchoPlugin] enabled on {REQUEST_TYPE} -> {REPLY_TYPE}")

    def on_disable(self) -> None:
        # The manager would also clear these, but doing it here is what keeps
        # the "unloading plugin ... (subs_left=N)" warning quiet: every handle
        # this plugin took is handed back by the plugin itself.
        for handle in list(self.subs):
            unsubscribe(handle)
        logger.info("[EchoPlugin] disabled; subscriptions released")

    async def on_chat(self, data: dict[str, Any]) -> None:
        message = str(data.get("message", ""))
        player = str(data.get("playername", "?"))
        logger.info(f"[EchoPlugin] chat from {player}: {message}")
        if not client_connected():
            # send_remote_event raises ClientNotConnectedError without a
            # client; probing first turns that into one log line instead of a
            # traceback in the bus log.
            logger.info("[EchoPlugin] no client attached, skipping the round trip")
            return
        await send_remote_event(REQUEST_TYPE, {"message": message, "playername": player})

    async def on_reply(self, data: dict[str, Any]) -> None:
        echo = data.get("echo")
        dumped = data.get("dump")
        logger.info(f"[EchoPlugin] client echoed {echo!r}")
        logger.info(f"[EchoPlugin] client dumped the table as {dumped!r}")
