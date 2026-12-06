from __future__ import annotations

import json

import pytest

from mwrc.commands import BUILTIN_COMMANDS
from mwrc.commands.base import CommandRegistry
from mwrc.commands.dump import MAX_DEPTH, MIN_DEPTH, clamp_depth, parse_dump_args
from mwrc.protocol import decode


class Recorder:
    def __init__(self) -> None:
        self.frames: list[dict[str, object]] = []

    async def send(self, frame: str) -> None:
        self.frames.append(json.loads(frame))


@pytest.fixture
def recorder(context) -> Recorder:
    sink = Recorder()
    context.active_client = sink
    return sink


def test_dump_is_registered() -> None:
    registry = CommandRegistry()
    for command_type in BUILTIN_COMMANDS:
        registry.register(command_type())
    assert "dump" in registry.names()
    assert set(registry.names()) == {
        "say",
        "loadstring",
        "showmsg",
        "stop",
        "pm",
        "cpm",
        "dump",
        "help",
        "status",
        "reload-config",
    }


async def test_dump_sends_a_loadstring_envelope(context, recorder: Recorder) -> None:
    registry = CommandRegistry()
    for command_type in BUILTIN_COMMANDS:
        registry.register(command_type())
    assert await registry.dispatch("/dump 1+1", context) is True
    frame = recorder.frames[0]
    assert frame["type"] == "loadstring"
    assert frame["data"]["noprint"] is True
    assert "MWRCClient.send_dump" in frame["data"]["message"]


async def test_dump_default_depth_is_four(context, recorder: Recorder) -> None:
    from mwrc.commands.dump import DumpCommand

    await DumpCommand().handle("x", context)
    message = recorder.frames[0]["data"]["message"]
    assert "max_depth = 4" in message


async def test_dump_depth_is_clamped_to_the_ceiling(context, recorder: Recorder) -> None:
    from mwrc.commands.dump import DumpCommand

    await DumpCommand().handle("x --depth 99", context)
    assert "max_depth = 16" in recorder.frames[0]["data"]["message"]


async def test_dump_depth_is_clamped_to_the_floor(context, recorder: Recorder) -> None:
    from mwrc.commands.dump import DumpCommand

    await DumpCommand().handle("x --depth 0", context)
    assert "max_depth = 1" in recorder.frames[0]["data"]["message"]


async def test_dump_file_maps_to_dump_to_file(context, recorder: Recorder) -> None:
    from mwrc.commands.dump import DumpCommand

    context.state["gateway"] = GatewayStub({"ok": True, "path": "/tmp/x.lua", "bytes": 18})
    await DumpCommand().handle("x --file /tmp/x.lua --depth 7", context)
    assert context.state["gateway"].requests == [
        ("dump_to_file", {"expr": "x", "path": "/tmp/x.lua", "max_depth": 7})
    ]


async def test_dump_without_a_client_warns_and_sends_nothing(context, recorder: Recorder) -> None:
    from loguru import logger

    from mwrc.commands.dump import DumpCommand

    command = DumpCommand()
    await command.handle("x", context)
    assert len(recorder.frames) == 1

    context.active_client = None
    errors: list[str] = []
    handler = logger.add(lambda m: errors.append(str(m)), level="ERROR")
    try:
        await command.handle("x", context)
    finally:
        logger.remove(handler)
    assert any("client is not connected" in line for line in errors)
    assert len(recorder.frames) == 1


class GatewayStub:
    def __init__(self, reply: dict[str, object] | Exception) -> None:
        self.reply = reply
        self.requests: list[tuple[str, dict[str, object]]] = []

    async def send_request(
        self, event_type: str, data: dict[str, object], *, timeout_seconds: float = 5.0
    ) -> object:
        from mwrc.protocol import Envelope

        self.requests.append((event_type, data))
        if isinstance(self.reply, Exception):
            raise self.reply
        return Envelope(type="dump_result", data=dict(self.reply))


async def test_dump_file_waits_for_the_reply_and_logs_bytes(context, recorder: Recorder) -> None:
    from loguru import logger

    from mwrc.commands.dump import DumpCommand

    context.state["gateway"] = GatewayStub({"ok": True, "path": "/tmp/x.lua", "bytes": 42})
    messages: list[str] = []
    handler = logger.add(lambda m: messages.append(str(m)), level="INFO")
    try:
        await DumpCommand().handle("x --file /tmp/x.lua", context)
    finally:
        logger.remove(handler)
    assert any("wrote 42 bytes to /tmp/x.lua" in line for line in messages)
    assert recorder.frames == [], "the request goes through the gateway, not a raw send"
    assert context.state["gateway"].requests == [
        ("dump_to_file", {"expr": "x", "path": "/tmp/x.lua", "max_depth": 4})
    ]


async def test_dump_failure_text_is_exact(context, recorder: Recorder) -> None:
    from loguru import logger

    from mwrc.commands.dump import DumpCommand

    context.state["gateway"] = GatewayStub({"ok": False, "path": "/tmp/x.lua", "err": "no io"})
    errors: list[str] = []
    handler = logger.add(lambda m: errors.append(str(m)), level="ERROR")
    try:
        await DumpCommand().handle("x --file /tmp/x.lua", context)
    finally:
        logger.remove(handler)
    assert any("dump: client could not write /tmp/x.lua: no io" in line for line in errors)


async def test_dump_file_timeout_is_one_error_line(context, recorder: Recorder) -> None:
    from loguru import logger

    from mwrc.commands.dump import DumpCommand
    from mwrc.server import RequestTimeoutError

    context.state["gateway"] = GatewayStub(RequestTimeoutError("no reply"))
    errors: list[str] = []
    handler = logger.add(lambda m: errors.append(str(m)), level="ERROR")
    try:
        await DumpCommand().handle("x --file /tmp/x.lua", context)
    finally:
        logger.remove(handler)
    assert any("dump: no reply" in line for line in errors)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("99", MAX_DEPTH),
        ("17", MAX_DEPTH),
        ("16", 16),
        ("4", 4),
        ("1", 1),
        ("0", MIN_DEPTH),
        ("-5", MIN_DEPTH),
    ],
)
def test_clamp_depth(raw: str, expected: int) -> None:
    assert clamp_depth(raw) == expected


def test_clamp_depth_rejects_a_non_number() -> None:
    with pytest.raises(ValueError):
        clamp_depth("deep")


def test_parse_dump_args_order_independent() -> None:
    assert parse_dump_args("--depth 9 1+1 --file out.lua") == ("1+1", "out.lua", 9)


def test_parse_dump_args_requires_an_expression() -> None:
    with pytest.raises(ValueError):
        parse_dump_args("--depth 3")


async def test_dump_command_error_envelope_shape(context) -> None:
    from mwrc.commands.dump import DumpCommand

    recorder = Recorder()
    context.active_client = recorder
    await DumpCommand().handle("x", context)
    envelope = decode(json.dumps(recorder.frames[0]))
    assert envelope.protocol == 1
    assert envelope.type == "loadstring"
