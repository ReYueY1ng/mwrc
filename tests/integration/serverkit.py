from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from mwrc.protocol import PROTOCOL_VERSION, Envelope, decode, encode
from mwrc.server import Gateway

TOKEN = "unit-test-token"
# A non-loopback origin, so this exercises the explicit allow-list rather than the loopback rule.
ALLOWED_ORIGIN = "http://192.168.1.10:11460"


class Capture(list[dict[str, object]]):
    pass


@asynccontextmanager
async def running(gateway: Gateway) -> AsyncIterator[int]:
    await gateway.start()
    try:
        yield gateway.bound_port
    finally:
        await gateway.stop()


async def handshake(ws: Any, token: str = TOKEN, protocol: int = PROTOCOL_VERSION) -> Envelope:
    await ws.send(encode(Envelope(type="hello", data={"token": token, "protocol": protocol})))
    return decode(await asyncio.wait_for(ws.recv(), 5))
