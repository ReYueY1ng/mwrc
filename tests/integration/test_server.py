from __future__ import annotations

import asyncio
import json

import pytest
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from mwrc.context import AppContext
from mwrc.protocol import Envelope, decode, encode
from mwrc.server import Gateway
from tests.integration.serverkit import ALLOWED_ORIGIN, TOKEN, Capture, handshake, running


async def test_no_origin_connects(gateway: Gateway) -> None:
    async with running(gateway) as port, connect(f"ws://127.0.0.1:{port}") as ws:
        assert ws.response.status_code == 101
        reply = await handshake(ws)
        assert reply.type == "hello_ok"


async def test_evil_origin_is_refused_before_handshake(gateway: Gateway) -> None:
    async with running(gateway) as port:
        with pytest.raises(InvalidStatus) as raised:
            async with connect(
                f"ws://127.0.0.1:{port}",
                additional_headers={"Origin": "https://evil.example"},
            ):
                pass
        assert raised.value.response.status_code == 403


async def test_allow_listed_origin_connects(gateway: Gateway) -> None:
    async with (
        running(gateway) as port,
        connect(f"ws://127.0.0.1:{port}", additional_headers={"Origin": ALLOWED_ORIGIN}) as ws,
    ):
        assert ws.response.status_code == 101
        assert (await handshake(ws)).type == "hello_ok"


async def test_loopback_ipv4_origin_from_the_real_client_connects(gateway: Gateway) -> None:
    """Regression: the game's LuaWebSocketMgr sends this Origin and used to be refused 403."""
    async with running(gateway) as port:
        origin = f"http://127.0.0.1:{port}"
        async with connect(f"ws://127.0.0.1:{port}", additional_headers={"Origin": origin}) as ws:
            assert ws.response.status_code == 101
            assert (await handshake(ws)).type == "hello_ok"


async def test_loopback_localhost_origin_connects(gateway: Gateway) -> None:
    origin = "http://localhost:11460"
    async with (
        running(gateway) as port,
        connect(f"ws://127.0.0.1:{port}", additional_headers={"Origin": origin}) as ws,
    ):
        assert ws.response.status_code == 101
        assert (await handshake(ws)).type == "hello_ok"


async def test_loopback_prefix_lookalike_origin_is_refused(gateway: Gateway) -> None:
    """Proves the loopback test parses the host instead of prefix-matching the origin string."""
    async with running(gateway) as port:
        with pytest.raises(InvalidStatus) as raised:
            async with connect(
                f"ws://127.0.0.1:{port}",
                additional_headers={"Origin": "http://127.0.0.1.evil.example"},
            ):
                pass
        assert raised.value.response.status_code == 403


async def test_bad_token_closes_with_the_documented_reason(
    gateway: Gateway, gateway_context: tuple[AppContext, Capture]
) -> None:
    context, seen = gateway_context
    async with running(gateway) as port, connect(f"ws://127.0.0.1:{port}") as ws:
        await ws.send(encode(Envelope(type="hello", data={"token": "wrong", "protocol": 1})))
        error = decode(await asyncio.wait_for(ws.recv(), 5))
        assert error.type == "error"
        assert error.data["code"] == "BAD_TOKEN"
        assert error.data["message"] == "token missing or invalid"
        with pytest.raises(ConnectionClosed) as raised:
            await asyncio.wait_for(ws.recv(), 5)
        assert raised.value.rcvd is not None
        assert raised.value.rcvd.reason == "bad token"
    assert seen == []
    assert context.active_client is None


async def test_protocol_mismatch_closes_with_the_documented_reason(gateway: Gateway) -> None:
    async with running(gateway) as port, connect(f"ws://127.0.0.1:{port}") as ws:
        envelope = Envelope(protocol=999, type="hello", data={"token": TOKEN})
        await ws.send(encode(envelope))
        error = decode(await asyncio.wait_for(ws.recv(), 5))
        assert error.data["code"] == "PROTOCOL_MISMATCH"
        assert error.data["message"] == "protocol 1 required; client sent 999"
        with pytest.raises(ConnectionClosed) as raised:
            await asyncio.wait_for(ws.recv(), 5)
        assert raised.value.rcvd.reason == "protocol mismatch"


async def test_protocol_mismatch_after_handshake_closes(
    gateway: Gateway, gateway_context: tuple[AppContext, Capture]
) -> None:
    _, seen = gateway_context
    async with running(gateway) as port, connect(f"ws://127.0.0.1:{port}") as ws:
        await handshake(ws)
        await ws.send(encode(Envelope(protocol=2, type="chat", data={"message": "x"})))
        error = decode(await asyncio.wait_for(ws.recv(), 5))
        assert error.data["code"] == "PROTOCOL_MISMATCH"
        with pytest.raises(ConnectionClosed) as raised:
            await asyncio.wait_for(ws.recv(), 5)
        assert raised.value.rcvd.reason == "protocol mismatch"
    assert seen == []


async def test_non_hello_first_frame_is_a_bad_token(gateway: Gateway) -> None:
    async with running(gateway) as port, connect(f"ws://127.0.0.1:{port}") as ws:
        await ws.send(encode(Envelope(type="chat", data={"message": "x"})))
        error = decode(await asyncio.wait_for(ws.recv(), 5))
        assert error.data["code"] == "BAD_TOKEN"
        with pytest.raises(ConnectionClosed) as raised:
            await asyncio.wait_for(ws.recv(), 5)
        assert raised.value.rcvd.reason == "bad token"


async def test_malformed_message_keeps_the_connection_open(
    gateway: Gateway, gateway_context: tuple[AppContext, Capture]
) -> None:
    _, seen = gateway_context
    async with running(gateway) as port, connect(f"ws://127.0.0.1:{port}") as ws:
        await handshake(ws)
        await ws.send(json.dumps({"type": 5}))
        error = decode(await asyncio.wait_for(ws.recv(), 5))
        assert error.data["code"] == "BAD_MESSAGE"
        await ws.send(encode(Envelope(type="chat", data={"message": "still here"})))
        await asyncio.sleep(0.1)
    assert [item["message"] for item in seen] == ["still here"]


async def test_batched_array_frames_are_unpacked(
    gateway: Gateway, gateway_context: tuple[AppContext, Capture]
) -> None:
    _, seen = gateway_context
    async with running(gateway) as port, connect(f"ws://127.0.0.1:{port}") as ws:
        await handshake(ws)
        batch = [
            json.loads(encode(Envelope(type="chat", data={"message": "one"}))),
            json.loads(encode(Envelope(type="chat", data={"message": "two"}))),
        ]
        await ws.send(json.dumps(batch))
        await asyncio.sleep(0.1)
    assert [item["message"] for item in seen] == ["one", "two"]


async def test_superseded_connection_is_closed_with_reason(
    gateway: Gateway, gateway_context: tuple[AppContext, Capture]
) -> None:
    context, _ = gateway_context
    async with running(gateway) as port:
        url = f"ws://127.0.0.1:{port}"
        async with connect(url) as first:
            await handshake(first)
            async with connect(url) as second:
                await handshake(second)
                with pytest.raises(ConnectionClosed) as raised:
                    await asyncio.wait_for(first.recv(), 5)
                assert raised.value.rcvd.reason == "superseded"
                assert context.active_client is not None


async def test_oversized_frame_is_refused_by_max_size(
    gateway: Gateway, gateway_context: tuple[AppContext, Capture]
) -> None:
    _, seen = gateway_context
    async with running(gateway) as port, connect(f"ws://127.0.0.1:{port}") as ws:
        await handshake(ws)
        payload = "x" * 8192
        with pytest.raises(ConnectionClosed):
            await ws.send(encode(Envelope(type="chat", data={"message": payload})))
            await asyncio.wait_for(ws.recv(), 5)
    assert seen == []


async def test_large_downlink_is_preceded_by_a_payload_hint(gateway: Gateway) -> None:
    async with running(gateway) as port, connect(f"ws://127.0.0.1:{port}") as ws:
        await handshake(ws)
        big = "x" * 10000
        await gateway.send(Envelope(type="showmsg", data={"message": big}))
        hint = decode(await asyncio.wait_for(ws.recv(), 5))
        raw = await asyncio.wait_for(ws.recv(), 5)
        assert isinstance(raw, str)
        assert hint.type == "payload_hint"
        assert hint.data == {"bytes": len(raw.encode("utf-8"))}
        assert decode(raw).data == {"message": big}

        await gateway.send(Envelope(type="showmsg", data={"message": "small"}))
        small = decode(await asyncio.wait_for(ws.recv(), 5))
        assert small.type == "showmsg"
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(ws.recv(), 0.1)


async def test_dump_payload_is_identical_when_sent_twice(
    gateway: Gateway, gateway_context: tuple[AppContext, Capture]
) -> None:
    context, _ = gateway_context

    class Recorder:
        def __init__(self) -> None:
            self.frames: list[str] = []

        async def send(self, frame: str) -> None:
            self.frames.append(frame)

    async with running(gateway) as port, connect(f"ws://127.0.0.1:{port}") as ws:
        await handshake(ws)
        from mwrc.commands.dump import DumpCommand

        recorder = Recorder()
        context.active_client = recorder
        command = DumpCommand()
        await command.handle("x", context)
        await command.handle("x", context)
        assert len(recorder.frames) == 2
        assert recorder.frames[0] == recorder.frames[1]
        context.active_client = ws


async def test_stop_command_sets_shutdown_event(
    gateway: Gateway, gateway_context: tuple[AppContext, Capture]
) -> None:
    context, _ = gateway_context
    from mwrc.commands.stop import StopCommand

    assert not context.shutdown.is_set()
    await StopCommand().handle("", context)
    assert context.shutdown.is_set()


async def test_a_non_ascii_token_is_refused_cleanly(gateway_context) -> None:
    context, _ = gateway_context
    from mwrc.server import Gateway

    context.config.token = "口令-🔑"
    gateway = Gateway(context)
    async with running(gateway) as port, connect(f"ws://127.0.0.1:{port}") as ws:
        await ws.send(encode(Envelope(type="hello", data={"token": "wrong"})))
        error = decode(await asyncio.wait_for(ws.recv(), 5))
        assert error.data["code"] == "BAD_TOKEN"
        with pytest.raises(ConnectionClosed) as raised:
            await asyncio.wait_for(ws.recv(), 5)
        assert raised.value.rcvd.reason == "bad token"


async def test_a_non_ascii_token_matches_when_supplied_verbatim(gateway_context) -> None:
    context, _ = gateway_context
    from mwrc.server import Gateway

    context.config.token = "口令-🔑"
    gateway = Gateway(context)
    async with running(gateway) as port, connect(f"ws://127.0.0.1:{port}") as ws:
        await ws.send(encode(Envelope(type="hello", data={"token": "口令-🔑"})))
        assert decode(await asyncio.wait_for(ws.recv(), 5)).type == "hello_ok"


async def test_a_probe_hello_does_not_supersede_the_connected_client(
    gateway_context,
) -> None:
    context, seen = gateway_context
    from mwrc.server import Gateway

    gateway = Gateway(context)
    async with running(gateway) as port:
        url = f"ws://127.0.0.1:{port}"
        async with connect(url) as game:
            await handshake(game)
            game_connection = context.active_client
            async with connect(url) as probe:
                await probe.send(
                    encode(
                        Envelope(
                            type="hello",
                            data={"token": TOKEN, "protocol": 1, "probe": True},
                        )
                    )
                )
                assert decode(await asyncio.wait_for(probe.recv(), 5)).type == "hello_ok"
            assert context.active_client is game_connection, "the probe took the client slot"
            await game.send(encode(Envelope(type="chat", data={"message": "still here"})))
            for _ in range(50):
                if seen:
                    break
                await asyncio.sleep(0.02)
    assert [item["message"] for item in seen] == ["still here"]


async def test_connect_and_disconnect_events_are_published(gateway_context) -> None:
    context, _ = gateway_context
    from mwrc.server import Gateway

    events: list[str] = []
    seen = {"connected": None, "disconnected": None}

    def on_connected(data):
        events.append("connected")
        seen["connected"] = context.client_connected

    def on_disconnected(data):
        events.append("disconnected")
        seen["disconnected"] = context.client_connected

    context.bus.subscribe("client.connected", on_connected)
    context.bus.subscribe("client.disconnected", on_disconnected)
    gateway = Gateway(context)
    async with running(gateway) as port, connect(f"ws://127.0.0.1:{port}") as ws:
        await handshake(ws)
        await asyncio.sleep(0.05)
    for _ in range(50):
        if "disconnected" in events:
            break
        await asyncio.sleep(0.02)
    assert events == ["connected", "disconnected"]
    assert seen["connected"] is True, "client.connected fired before active_client was set"
    assert seen["disconnected"] is False, (
        "client.disconnected fired before active_client was cleared"
    )


async def test_a_superseded_connection_does_not_announce_a_disconnect(gateway_context) -> None:
    context, _ = gateway_context
    from mwrc.server import Gateway

    events: list[tuple[str, bool]] = []
    context.bus.subscribe(
        "client.connected", lambda d: events.append(("connected", context.client_connected))
    )
    context.bus.subscribe(
        "client.disconnected",
        lambda d: events.append(("disconnected", context.client_connected)),
    )
    gateway = Gateway(context)
    async with running(gateway) as port:
        url = f"ws://127.0.0.1:{port}"
        async with connect(url) as first:
            await handshake(first)
            async with connect(url) as second:
                await handshake(second)
                for _ in range(50):
                    if any(kind == "connected" for kind, _ in events[1:]):
                        break
                    await asyncio.sleep(0.02)
    await asyncio.sleep(0.1)
    kinds = [kind for kind, _ in events]
    assert kinds.count("connected") == 2
    first_disconnect = kinds.index("disconnected") if "disconnected" in kinds else None
    assert first_disconnect is None or first_disconnect > 1, (
        f"the superseded connection announced a disconnect before the replacement was up: {kinds}"
    )
    assert all(connected for kind, connected in events if kind == "connected")


async def test_send_request_resolves_the_reply_with_the_same_id(gateway_context) -> None:
    context, _ = gateway_context
    from mwrc.server import Gateway

    gateway = Gateway(context)
    async with running(gateway) as port, connect(f"ws://127.0.0.1:{port}") as ws:
        await handshake(ws)
        task = asyncio.ensure_future(gateway.send_request("Ping", {"n": 1}, timeout_seconds=3))
        request = decode(await asyncio.wait_for(ws.recv(), 3))
        assert request.type == "Ping"
        assert request.id is not None
        await ws.send(
            encode(
                Envelope(
                    type="Pong",
                    id=request.id,
                    data={"echo": request.data["n"]},
                )
            )
        )
        reply = await task
    assert reply.type == "Pong"
    assert reply.id == request.id
    assert reply.data == {"echo": 1}
    assert gateway._pending == {}


async def test_send_request_times_out(gateway_context) -> None:
    context, _ = gateway_context
    from mwrc.server import Gateway, RequestTimeoutError

    gateway = Gateway(context)
    async with running(gateway) as port, connect(f"ws://127.0.0.1:{port}") as ws:
        await handshake(ws)
        with pytest.raises(RequestTimeoutError):
            await gateway.send_request("Ping", {}, timeout_seconds=0.2)
    assert gateway._pending == {}


async def test_send_request_fails_when_the_client_goes_away(gateway_context) -> None:
    context, _ = gateway_context
    from mwrc.server import Gateway, RequestCancelledError

    gateway = Gateway(context)
    async with running(gateway) as port:
        ws = await connect(f"ws://127.0.0.1:{port}")
        try:
            await handshake(ws)
            task = asyncio.ensure_future(gateway.send_request("Ping", {}, timeout_seconds=5))
            await asyncio.wait_for(ws.recv(), 3)
        finally:
            await ws.close()
        with pytest.raises(RequestCancelledError):
            await asyncio.wait_for(task, 3)


async def test_heartbeat_measures_a_round_trip(gateway_context, monkeypatch) -> None:
    context, _ = gateway_context
    from mwrc import server as server_module
    from mwrc.server import Gateway

    monkeypatch.setattr(server_module, "HEARTBEAT_INTERVAL_SECONDS", 0.05)
    gateway = Gateway(context)
    async with running(gateway) as port, connect(f"ws://127.0.0.1:{port}") as ws:
        await handshake(ws)

        async def answer() -> None:
            ping = decode(await asyncio.wait_for(ws.recv(), 5))
            assert ping.type == "ping"
            await ws.send(encode(Envelope(type="pong", id=ping.id, data={})))

        await answer()
        for _ in range(100):
            if gateway.last_latency_ms is not None:
                break
            await asyncio.sleep(0.02)
        assert gateway.last_latency_ms is not None
        assert gateway.last_latency_ms >= 0
    assert gateway.last_latency_ms is None


async def test_a_frame_over_max_message_bytes_gets_a_reason(gateway_context) -> None:
    context, _ = gateway_context
    from mwrc.server import Gateway

    context.config.max_message_bytes = 64
    gateway = Gateway(context)
    assert gateway._too_large("x" * 65) == (65, 64)
    assert gateway._too_large("x" * 64) is None
    assert gateway._too_large(b"y" * 100) == (100, 64)
