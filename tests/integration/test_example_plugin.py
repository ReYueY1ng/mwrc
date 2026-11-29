from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from loguru import logger

from mwrc.config import AppConfig
from mwrc.context import AppContext, init_context, reset_context
from mwrc.paths import AppPaths
from mwrc.pluginmgr import PluginManager
from mwrc.protocol import decode

EXAMPLE_DIR = Path(__file__).resolve().parents[2] / "examples" / "echo-plugin"
CLIENT_LUA = Path(__file__).resolve().parents[2] / "client" / "lua"
REQUEST_TYPE = "EchoRequest"
REPLY_TYPE = "EchoReply"
LUAIIT = shutil.which("luajit")


@dataclass
class FakeClient:
    """Records sent frames and answers an EchoRequest the way client.lua does."""

    bus: Any
    frames: list[dict[str, Any]] = field(default_factory=list)

    async def send(self, text: str) -> None:
        envelope = decode(text)
        self.frames.append(json.loads(text))
        if envelope.type == REQUEST_TYPE:
            self.bus.publish(
                REPLY_TYPE,
                {
                    "echo": envelope.data["message"],
                    "dump": "{\n    length = 2\n}",
                },
            )

    def types(self) -> list[str]:
        return [frame["type"] for frame in self.frames]

    def requests(self) -> list[dict[str, Any]]:
        return [frame["data"] for frame in self.frames if frame["type"] == REQUEST_TYPE]


@pytest.fixture
def example_paths(paths: AppPaths) -> AppPaths:
    paths.plugin_dir.mkdir(parents=True)
    shutil.copytree(EXAMPLE_DIR, paths.plugin_dir / "EchoPlugin")
    return paths


@pytest.fixture
async def harness(
    example_paths: AppPaths,
) -> AsyncIterator[tuple[PluginManager, AppContext, FakeClient]]:
    reset_context()
    context = init_context(AppConfig(token="example-test", port=0), example_paths)
    context.host_loop = asyncio.get_running_loop()
    context.bus.bind_loop(context.host_loop)
    manager = PluginManager(context)
    context.plugins = manager
    client = FakeClient(bus=context.bus)
    context.active_client = client
    yield manager, context, client
    reset_context()


async def settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


def chat(message: str, player: str = "Ada") -> dict[str, Any]:
    return {"uin": 10001, "playername": player, "message": message, "msgtype": 0}


async def test_manifest_ships_disabled_and_installs_cleanly() -> None:
    manifest = json.loads((EXAMPLE_DIR / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["enabled"] is False
    assert manifest["name"] == "EchoPlugin"
    assert manifest["type"] == "both"
    assert manifest["min_mwrc_version"] == "2.0.0"


async def test_enable_chat_reply_then_disable_stops_replies(
    harness: tuple[PluginManager, AppContext, FakeClient],
) -> None:
    manager, context, client = harness

    assert manager.discover() == []
    assert manager.set_enabled("EchoPlugin", True) is True
    assert manager.load("EchoPlugin") is True
    plugin = manager.loaded["EchoPlugin"]
    assert plugin.enabled is True
    assert len(plugin.subs) == 2

    context.bus.publish("chat", chat("hello"))
    await settle()

    assert client.types() == [REQUEST_TYPE]
    assert client.requests() == [{"message": "hello", "playername": "Ada"}]

    assert manager.disable("EchoPlugin") is True
    assert plugin.enabled is False
    assert plugin.subs == []
    assert context.bus.subscriber_count("chat") == 0
    assert context.bus.subscriber_count(REPLY_TYPE) == 0

    client.frames.clear()
    context.bus.publish("chat", chat("after disable"))
    await settle()
    assert client.frames == []


async def test_loading_twice_does_not_double_subscribe(
    harness: tuple[PluginManager, AppContext, FakeClient],
) -> None:
    manager, context, client = harness
    manager.set_enabled("EchoPlugin", True)

    assert manager.load("EchoPlugin") is True
    assert manager.load("EchoPlugin") is True
    assert context.bus.subscriber_count("chat") == 1
    assert context.bus.subscriber_count(REPLY_TYPE) == 1
    assert len(manager.loaded["EchoPlugin"].subs) == 2

    context.bus.publish("chat", chat("once"))
    await settle()

    assert len(client.requests()) == 1


async def test_reload_does_not_double_subscribe(
    harness: tuple[PluginManager, AppContext, FakeClient],
) -> None:
    manager, context, client = harness
    manager.set_enabled("EchoPlugin", True)
    manager.load("EchoPlugin")

    assert manager.reload("EchoPlugin") is True
    assert context.bus.subscriber_count("chat") == 1
    assert context.bus.subscriber_count(REPLY_TYPE) == 1

    context.bus.publish("chat", chat("reloaded"))
    await settle()

    assert len(client.requests()) == 1


async def test_chat_without_a_client_does_not_raise(
    harness: tuple[PluginManager, AppContext, FakeClient],
) -> None:
    manager, context, client = harness
    manager.set_enabled("EchoPlugin", True)
    manager.load("EchoPlugin")
    context.active_client = None

    context.bus.publish("chat", chat("nobody home"))
    await settle()

    assert client.frames == []
    assert context.bus.subscriber_count("chat") == 1


async def test_reply_handler_logs_the_echo_and_the_dump(
    harness: tuple[PluginManager, AppContext, FakeClient],
) -> None:
    manager, context, _client = harness
    manager.set_enabled("EchoPlugin", True)
    manager.load("EchoPlugin")

    infos: list[str] = []
    handler = logger.add(lambda message: infos.append(str(message)), level="INFO")
    try:
        context.bus.publish("chat", chat("dump me"))
        await settle()
    finally:
        logger.remove(handler)

    joined = "\n".join(infos)
    assert "[EchoPlugin] chat from Ada: dump me" in joined
    assert "client echoed 'dump me'" in joined
    assert "client dumped the table as" in joined


async def test_load_log_line_is_the_documented_contract(
    harness: tuple[PluginManager, AppContext, FakeClient],
) -> None:
    manager, _context, _client = harness
    manager.set_enabled("EchoPlugin", True)

    infos: list[str] = []
    handler = logger.add(lambda message: infos.append(str(message)), level="INFO")
    try:
        assert manager.load("EchoPlugin") is True
    finally:
        logger.remove(handler)

    assert any("loaded plugin EchoPlugin (entry=server.py, subs=2)" in line for line in infos), (
        infos
    )


async def test_future_min_version_is_refused_naming_both_versions(
    example_paths: AppPaths,
) -> None:
    manifest_path = example_paths.plugin_dir / "EchoPlugin" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["min_mwrc_version"] = "99.0.0"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    reset_context()
    context = init_context(AppConfig(token="example-test", port=0), example_paths)
    context.bus.bind_loop(asyncio.get_running_loop())
    manager = PluginManager(context)
    client = FakeClient(bus=context.bus)
    context.active_client = client

    errors: list[str] = []
    handler = logger.add(lambda message: errors.append(str(message)), level="ERROR")
    try:
        manager.set_enabled("EchoPlugin", True)
        assert manager.load("EchoPlugin") is False
    finally:
        logger.remove(handler)

    assert "EchoPlugin" not in manager.loaded
    assert context.bus.subscriber_count("chat") == 0

    refusal = [line for line in errors if "EchoPlugin" in line]
    assert len(refusal) == 1, errors
    line = refusal[0]
    assert "99.0.0" in line
    assert "2.0.0" in line
    assert "requires mwrc >= 99.0.0, this is 2.0.0" in line
    reset_context()


CLIENT_HARNESS = r"""
local ROOT = arg[1]
local DIR = arg[2]
local pluginmgr = assert(loadfile(DIR .. "/pluginmgr.lua"))()
local events = assert(loadfile(DIR .. "/events.lua"))()
local serialize = assert(loadfile(DIR .. "/serialize.lua"))()

local frames, added, removed = {}, 0, 0
local eventMgr = events.new()
local addEvent, removeEvent = eventMgr.addEvent, eventMgr.removeEvent
function eventMgr:addEvent(name, fn)
    added = added + 1
    return addEvent(self, name, fn)
end
function eventMgr:removeEvent(name, handle)
    removed = removed + 1
    return removeEvent(self, name, handle)
end

_G.MWRCClient = {
    eventMgr = eventMgr,
    dump = function(value, opts) return serialize.dump(value, opts) end,
    sendRemoteEvent = function(_, name, data)
        local payload = {}
        for k, v in pairs(data) do payload[k] = v end
        payload.type = name
        frames[#frames + 1] = payload
        return true
    end,
}

local mgr = pluginmgr.new({
    load = function(source) return assert(loadstring(source)) end,
    notify = function() end,
})
local source = assert(io.open(ROOT .. "/examples/echo-plugin/client.lua", "rb")):read("*a")
assert(mgr:loadPlugin(source, "EchoPlugin", "/plugins/EchoPlugin"), "loadPlugin failed")
assert(mgr.plugins.EchoPlugin == true, "plugin is not enabled after load")
assert(added == 1, "expected one addEvent, got " .. added)

eventMgr:triggerEvent("EchoRequest", { protocol = 1, type = "EchoRequest",
    data = { message = "hello", playername = "Ada" } })
assert(#frames == 1, "expected one reply, got " .. #frames)
assert(frames[1].type == "EchoReply", "reply type is " .. tostring(frames[1].type))
assert(frames[1].data.echo == "hello", "echo is " .. tostring(frames[1].data.echo))
assert(type(frames[1].data.dump) == "string" and #frames[1].data.dump > 0, "no dump")

assert(mgr:disablePlugin("EchoPlugin"), "disable failed")
assert(removed == 1, "expected one removeEvent, got " .. removed)
assert(eventMgr:triggerEvent("EchoRequest", { protocol = 1, type = "EchoRequest",
    data = { message = "again" } }) == 0, "handler survived disable")
assert(#frames == 1, "a reply escaped after disable")

assert(mgr:enablePlugin("EchoPlugin"), "re-enable failed")
assert(added == 2, "re-enable did not re-register")
assert(mgr:unloadPlugin("EchoPlugin"), "unload failed")
assert(mgr:getPlugin("EchoPlugin") == nil, "still loaded after unload")
print("ok")
"""


def test_client_half_runs_through_the_real_lifecycle(tmp_path: Path) -> None:
    if LUAIIT is None:
        pytest.skip("luajit is not installed; the Lua half is checked on dev machines")
    script = tmp_path / "harness.lua"
    script.write_text(CLIENT_HARNESS, encoding="utf-8")
    result = subprocess.run(
        [LUAIIT, str(script), str(EXAMPLE_DIR.parents[1]), str(CLIENT_LUA)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"
