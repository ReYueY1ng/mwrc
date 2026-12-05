from __future__ import annotations

from typing import Any

from mwrc.bus import Bus
from mwrc.config import AppConfig
from mwrc.context import AppContext, init_context
from mwrc.events import BUILTIN_EVENTS, register_builtin
from mwrc.events.print import PrintEvent
from mwrc.paths import AppPaths


def make_context(paths: AppPaths) -> AppContext:
    return init_context(AppConfig(token="t", port=0), paths)


def test_four_builtin_events_are_registered(paths) -> None:
    context = make_context(paths)
    register_builtin(context)
    assert {event.event for event in BUILTIN_EVENTS} == {"chat", "init", "print", "ListPlugins"}
    for kind in ("chat", "init", "print", "ListPlugins"):
        assert context.bus.subscriber_count(kind) >= 1


def test_handler_names_are_assertable_on_the_context(paths) -> None:
    context = make_context(paths)
    register_builtin(context)
    assert context.bus.handler_names("chat") == ("dispatch",)
    assert context.bus.handler_names("init") == ("dispatch",)
    assert context.bus.handler_names("print") == ("dispatch",)
    assert context.bus.handler_names("ListPlugins") == ("dispatch",)


async def test_chat_formats_system_and_player_lines(paths) -> None:
    from loguru import logger

    context = make_context(paths)
    service = type(
        "Harness",
        (),
        {
            "context": context,
            "handle": __import__("mwrc.events.chat", fromlist=["ChatEvent"]).ChatEvent.handle,
        },
    )()
    messages: list[str] = []
    handler = logger.add(lambda m: messages.append(str(m)), level="INFO")
    try:
        service.handle({"uin": 0, "message": "server says hi"})
        service.handle({"uin": 7, "playername": "Ada", "message": "hello", "msgtype": 0})
        service.handle({"uin": 9, "playername": "Bob", "message": "psst", "msgtype": 3})
    finally:
        logger.remove(handler)
    assert "[Chat] server says hi" in messages[0]
    assert "[Chat] Ada (7): hello" in messages[1]
    assert "[Friend] Bob (9): psst" in messages[2]


def test_chunked_print_is_assembled_in_order(paths) -> None:
    from loguru import logger

    context = make_context(paths)
    event = PrintEvent(context)
    messages: list[str] = []
    handler = logger.add(lambda m: messages.append(m.record["message"]), level="INFO")
    try:
        event.handle(
            {"tag": "dump", "level": "info", "message": "AAA", "chunk": {"index": 1, "total": 3}}
        )
        event.handle(
            {"tag": "dump", "level": "info", "message": "BBB", "chunk": {"index": 0, "total": 3}}
        )
        assert messages == []
        event.handle(
            {"tag": "dump", "level": "info", "message": "CCC", "chunk": {"index": 2, "total": 3}}
        )
    finally:
        logger.remove(handler)
    assert messages == ["[dump] BBBAAACCC"]


def test_print_level_falls_back_to_info(paths) -> None:
    from loguru import logger

    context = make_context(paths)
    event = PrintEvent(context)
    levels: list[str] = []

    def sink(message: Any) -> None:
        levels.append(message.record["level"].name)

    handler = logger.add(sink, level="TRACE")
    try:
        event.handle({"tag": "x", "level": "LOUD", "message": "hi"})
    finally:
        logger.remove(handler)
    assert levels == ["INFO"]


def test_list_plugins_records_state(paths) -> None:
    context = make_context(paths)
    register_builtin(context)
    context.bus.publish("ListPlugins", {"plugins": ["a", "b"]})
    assert context.state["client_plugins"] == ["a", "b"]


def test_one_based_chunk_indices_are_assembled_unshifted(paths) -> None:
    from loguru import logger

    event = PrintEvent(make_context(paths))
    messages: list[str] = []
    handler = logger.add(lambda m: messages.append(m.record["message"]), level="INFO")
    try:
        for index, part in ((1, "AA"), (3, "CC"), (2, "BB")):
            event.handle(
                {
                    "tag": "p",
                    "message": part,
                    "chunk": {"index": index, "total": 3},
                }
            )
    finally:
        logger.remove(handler)
    assert messages == ["[p] AABBCC"]


def test_a_non_numeric_chunk_index_is_dropped_without_raising(paths) -> None:
    from loguru import logger

    event = PrintEvent(make_context(paths))
    messages: list[str] = []
    errors: list[str] = []
    info = logger.add(
        lambda m: messages.append(m.record["message"]),
        level="INFO",
        filter=lambda record: record["level"].name == "INFO",
    )
    warn = logger.add(lambda m: errors.append(m.record["message"]), level="WARNING")
    try:
        event.handle({"tag": "p", "message": "x", "chunk": {"index": "nope", "total": 2}})
        event.handle({"tag": "p", "message": "B", "chunk": {"index": 1, "total": 2}})
    finally:
        logger.remove(info)
        logger.remove(warn)
    assert messages == []
    assert any("malformed chunk" in message for message in errors)


def test_a_complete_message_clears_a_stale_partial_chunk(paths) -> None:
    from loguru import logger

    event = PrintEvent(make_context(paths))
    messages: list[str] = []
    handler = logger.add(lambda m: messages.append(m.record["message"]), level="INFO")
    try:
        event.handle({"tag": "p", "message": "A", "chunk": {"index": 0, "total": 2}})
        event.handle({"tag": "p", "message": "whole"})
        event.handle({"tag": "p", "message": "B", "chunk": {"index": 1, "total": 2}})
    finally:
        logger.remove(handler)
    assert messages == ["[p] whole"]


def test_a_pending_chunk_expires(paths, monkeypatch) -> None:
    from mwrc.events import print as print_event

    event = PrintEvent(make_context(paths))
    clock = [100.0]
    monkeypatch.setattr(print_event.time, "monotonic", lambda: clock[0])
    event.handle({"tag": "p", "message": "A", "chunk": {"index": 0, "total": 2}})
    assert event._pending
    clock[0] += print_event.PENDING_TTL_SECONDS + 1
    event.handle({"tag": "other", "message": "x", "chunk": {"index": 0, "total": 2}})
    assert "p" not in event._pending


def test_bus_field_default_is_a_bus() -> None:
    assert isinstance(Bus(), Bus)


async def test_an_async_event_handler_exception_is_logged(paths) -> None:
    import asyncio

    from loguru import logger

    event = PrintEvent(make_context(paths))
    errors: list[str] = []
    handler = logger.add(
        lambda m: errors.append(m.record["message"]),
        level="ERROR",
        filter=lambda record: record["level"].name == "ERROR",
    )
    try:

        async def explode(_data):
            raise RuntimeError("handler exploded")

        event.handle = explode
        event.dispatch({"message": "x"})
        await asyncio.sleep(0.05)
    finally:
        logger.remove(handler)
    assert any("unhandled exception in async handler" in message for message in errors)
