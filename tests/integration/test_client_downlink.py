from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from websockets.asyncio.client import connect

from mwrc.commands.loadstring import LoadStringCommand
from mwrc.context import AppContext
from mwrc.protocol import decode
from mwrc.server import Gateway
from tests.integration.serverkit import Capture, handshake, running

ROOT = Path(__file__).resolve().parents[2]
LUAJIT = shutil.which("luajit")


def test_loadstring_downlink_is_evaluated_by_the_real_client(
    gateway: Gateway, gateway_context: tuple[AppContext, Capture]
) -> None:
    if LUAJIT is None:
        pytest.skip("luajit is not installed; the client half is checked on dev machines")

    async def scenario() -> tuple[str, dict[str, object]]:
        async with running(gateway) as port, connect(f"ws://127.0.0.1:{port}") as ws:
            assert (await handshake(ws)).type == "hello_ok"
            context = gateway_context[0]
            await LoadStringCommand().handle("return 1+1", context)
            downlink = await asyncio.wait_for(ws.recv(), 5)
            assert isinstance(downlink, str)
            return downlink, json.loads(downlink)

    downlink, frame = asyncio.run(scenario())
    assert decode(downlink).type == "loadstring"
    assert frame["data"] == {"message": "return 1+1", "noprint": False}
    assert "message" not in frame, "the server puts a full envelope on the wire"

    probe = "\n".join(
        [
            f"local ROOT = {str(ROOT)!r}",
            'local F = assert(loadfile(ROOT .. "/tests/lua/fake_env.lua"))()',
            'local B = assert(loadfile(ROOT .. "/client/MWRCClient.lua"))',
            "local game = F.install()",
            "assert(B)()",
            "local sock = _G.MWRCWebSocket.sock",
            'sock:feed(\'{"protocol":1,"type":"hello_ok","data":{"protocol":1}}\')',
            f"sock:feed({downlink!r})",
            "local written = game.frames[#game.frames]",
            "local ok, decoded = pcall(game.cjson.decode, written)",
            'if not ok then print("CLIENT_UNREADABLE " .. tostring(decoded)) os.exit(3) end',
            "local message",
            "if decoded.type then message = decoded.message",
            "else message = decoded[1] and decoded[1].message end",
            'print("CLIENT_REPLY " .. (tostring(message):gsub("\\n", " | ")))',
            "game.uninstall()",
            "",
        ]
    )
    result = subprocess.run(
        [LUAJIT, "-e", probe], capture_output=True, text=True, timeout=60, cwd=ROOT
    )
    assert result.returncode == 0, result.stderr
    reply = [line for line in result.stdout.splitlines() if line.startswith("CLIENT_REPLY ")]
    assert len(reply) == 1, result.stdout
    body = reply[0][len("CLIENT_REPLY ") :]
    assert "[2] = 2" in body, f"the real client did not evaluate the downlink: {body!r}"
