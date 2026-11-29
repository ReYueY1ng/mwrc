from __future__ import annotations

import asyncio
import json

import pytest
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from tests.integration.serverkit import TOKEN, handshake, running


def flat(**fields: object) -> str:
    return json.dumps(fields)


async def test_flat_chat_frame_reaches_the_handler(gateway, gateway_context) -> None:
    _, seen = gateway_context
    async with running(gateway) as port, connect(f"ws://127.0.0.1:{port}") as ws:
        await handshake(ws)
        await ws.send(flat(type="chat", uin=7, playername="Ada", message="hi", msgtype=0))
        await asyncio.sleep(0.1)
    assert seen == [{"uin": 7, "playername": "Ada", "message": "hi", "msgtype": 0}]


async def test_flat_print_frame_keeps_its_fields(gateway, gateway_context) -> None:
    _, seen = gateway_context
    async with running(gateway) as port, connect(f"ws://127.0.0.1:{port}") as ws:
        await handshake(ws)
        gateway._context.bus.subscribe("print", seen.append)
        await ws.send(flat(type="print", tag="t", level="info", message="hello"))
        await asyncio.sleep(0.1)
    assert seen == [{"tag": "t", "level": "info", "message": "hello"}]


async def test_enveloped_chat_still_works(gateway, gateway_context) -> None:
    from mwrc.protocol import Envelope, encode

    _, seen = gateway_context
    async with running(gateway) as port, connect(f"ws://127.0.0.1:{port}") as ws:
        await handshake(ws)
        await ws.send(encode(Envelope(type="chat", data={"uin": 1, "message": "env"})))
        await asyncio.sleep(0.1)
    assert seen == [{"uin": 1, "message": "env"}]


async def test_unknown_key_beside_data_is_still_rejected(gateway, gateway_context) -> None:
    _, seen = gateway_context
    async with running(gateway) as port, connect(f"ws://127.0.0.1:{port}") as ws:
        await handshake(ws)
        await ws.send(json.dumps({"protocol": 1, "type": "chat", "data": {}, "surprise": 1}))
        error = json.loads(await asyncio.wait_for(ws.recv(), 5))
        assert error["data"]["code"] == "BAD_MESSAGE"
        await ws.send(flat(type="chat", uin=2, message="after"))
        await asyncio.sleep(0.1)
    assert [item["message"] for item in seen] == ["after"]


async def test_type_that_is_not_a_string_is_still_a_bad_message(gateway) -> None:
    async with running(gateway) as port, connect(f"ws://127.0.0.1:{port}") as ws:
        await handshake(ws)
        await ws.send(json.dumps({"type": 5}))
        error = json.loads(await asyncio.wait_for(ws.recv(), 5))
        assert error["data"]["code"] == "BAD_MESSAGE"
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(ws.recv(), 0.2)


async def test_flat_hello_is_accepted(gateway) -> None:
    async with running(gateway) as port, connect(f"ws://127.0.0.1:{port}") as ws:
        await ws.send(flat(type="hello", protocol=1, token=TOKEN))
        reply = json.loads(await asyncio.wait_for(ws.recv(), 5))
        assert reply["type"] == "hello_ok"


async def test_flat_hello_with_a_bad_token_still_closes(gateway) -> None:
    async with running(gateway) as port, connect(f"ws://127.0.0.1:{port}") as ws:
        await ws.send(flat(type="hello", protocol=1, token="wrong"))
        error = json.loads(await asyncio.wait_for(ws.recv(), 5))
        assert error["data"]["code"] == "BAD_TOKEN"
        with pytest.raises(ConnectionClosed) as raised:
            await asyncio.wait_for(ws.recv(), 5)
        assert raised.value.rcvd is not None
        assert raised.value.rcvd.reason == "bad token"


async def test_flat_frame_of_an_unknown_type_is_not_lifted(gateway) -> None:
    async with running(gateway) as port, connect(f"ws://127.0.0.1:{port}") as ws:
        await handshake(ws)
        await ws.send(flat(type="mystery", thing=1))
        error = json.loads(await asyncio.wait_for(ws.recv(), 5))
        assert error["data"]["code"] == "BAD_MESSAGE"


async def test_batched_flat_frames_are_unpacked(gateway, gateway_context) -> None:
    _, seen = gateway_context
    async with running(gateway) as port, connect(f"ws://127.0.0.1:{port}") as ws:
        await handshake(ws)
        batch = [
            json.loads(flat(type="chat", uin=1, message="one")),
            json.loads(flat(type="chat", uin=2, message="two")),
        ]
        await ws.send(json.dumps(batch))
        await asyncio.sleep(0.1)
    assert [item["message"] for item in seen] == ["one", "two"]
