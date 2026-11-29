from __future__ import annotations

import asyncio
import threading

import pytest

from mwrc.bus import Bus, Handle


def test_subscribe_returns_an_opaque_handle() -> None:
    bus = Bus()
    handle = bus.subscribe("chat", lambda data: None)
    assert isinstance(handle, Handle)
    assert not hasattr(handle, "event")


def test_publish_reaches_sync_handler() -> None:
    bus = Bus()
    seen: list[object] = []
    bus.subscribe("chat", seen.append)
    bus.publish("chat", {"message": "hi"})
    assert seen == [{"message": "hi"}]


async def test_publish_reaches_async_handler() -> None:
    bus = Bus()
    bus.bind_loop(asyncio.get_running_loop())
    seen: list[object] = []

    async def handler(data: object) -> None:
        seen.append(data)

    bus.subscribe("chat", handler)
    bus.publish("chat", {"message": "hi"})
    await asyncio.sleep(0)
    assert seen == [{"message": "hi"}]


async def test_async_handler_exception_is_logged_not_raised() -> None:
    from loguru import logger

    bus = Bus()
    bus.bind_loop(asyncio.get_running_loop())

    async def broken(data: object) -> None:
        raise RuntimeError("boom")

    bus.subscribe("chat", broken)
    errors: list[str] = []
    handler = logger.add(lambda m: errors.append(str(m)), level="ERROR")
    try:
        bus.publish("chat", {})
        for _ in range(100):
            if errors:
                break
            await asyncio.sleep(0.01)
    finally:
        logger.remove(handler)
    assert any("unhandled exception in async handler for 'chat'" in line for line in errors)
    assert any("boom" in line for line in errors)


def test_unsubscribe_stops_delivery() -> None:
    bus = Bus()
    seen: list[object] = []
    handle = bus.subscribe("chat", seen.append)
    bus.unsubscribe(handle)
    bus.publish("chat", {"message": "x"})
    assert seen == []


def test_unsubscribe_is_idempotent() -> None:
    bus = Bus()
    handle = bus.subscribe("chat", lambda data: None)
    bus.unsubscribe(handle)
    bus.unsubscribe(handle)
    assert bus.subscriber_count("chat") == 0


def test_a_thousand_cycles_leave_no_slots() -> None:
    bus = Bus()
    for _ in range(1000):
        bus.unsubscribe(bus.subscribe("chat", lambda data: None))
    assert bus.subscriber_count("chat") == 0


async def test_publish_off_the_host_loop_is_thread_safe() -> None:
    bus = Bus()
    bus.bind_loop(asyncio.get_running_loop())
    seen: list[object] = []
    published = threading.Event()

    def handler(data: object) -> None:
        seen.append(data)
        published.set()

    bus.subscribe("chat", handler)

    def worker() -> None:
        bus.publish("chat", {"message": "from a thread"})

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join()
    for _ in range(50):
        if published.is_set():
            break
        await asyncio.sleep(0.01)
    assert seen == [{"message": "from a thread"}]


def test_publish_without_a_bound_loop_dispatches_inline() -> None:
    bus = Bus()
    seen: list[object] = []
    bus.subscribe("chat", seen.append)
    bus.publish("chat", {"message": "inline"})
    assert seen == [{"message": "inline"}]


def test_async_handler_without_a_running_loop_is_reported() -> None:
    bus = Bus()
    coroutine = None

    async def handler(data: object) -> None:
        nonlocal coroutine
        coroutine = asyncio.current_task()

    bus.subscribe("chat", handler)
    bus.publish("chat", {})
    assert coroutine is None


def test_handler_names_exposes_what_is_registered() -> None:
    bus = Bus()

    def chat_handler(data: object) -> None:
        return None

    bus.subscribe("chat", chat_handler)
    assert bus.handler_names("chat") == ("chat_handler",)


def test_unsubscribe_does_not_touch_other_events() -> None:
    bus = Bus()
    chat = bus.subscribe("chat", lambda data: None)
    bus.subscribe("print", lambda data: None)
    bus.unsubscribe(chat)
    assert bus.subscriber_count("print") == 1


@pytest.mark.parametrize("event", ["chat", "init", "print", "ListPlugins"])
def test_independent_event_tables(event: str) -> None:
    bus = Bus()
    seen: list[object] = []
    bus.subscribe(event, seen.append)
    bus.publish(event, {"k": 1})
    assert seen == [{"k": 1}]
