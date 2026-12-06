from __future__ import annotations

import asyncio
import gc
import threading

from loguru import logger

from mwrc.commands.base import CommandRegistry
from mwrc.console import Console


class KeyboardInterruptSession:
    """Raises the way prompt_toolkit's prompt does when Ctrl-C lands on it."""

    def __init__(self) -> None:
        self.prompted = 0

    async def prompt_async(self, message: str = "") -> str:
        self.prompted += 1
        raise KeyboardInterrupt()


class EofSession:
    def __init__(self) -> None:
        self.prompted = 0

    async def prompt_async(self, message: str = "") -> str:
        self.prompted += 1
        raise EOFError()


class SilentSession:
    def __init__(self) -> None:
        self.prompted = 0

    async def prompt_async(self, message: str = "") -> str:
        self.prompted += 1
        await asyncio.sleep(60)
        return ""


async def test_console_exits_within_two_seconds_when_shutdown_fires(context) -> None:
    session = SilentSession()
    console = Console(context, CommandRegistry(), session=session)
    task = asyncio.create_task(console.run())
    await asyncio.sleep(0.05)
    context.shutdown.set()
    await asyncio.wait_for(task, timeout=2.0)
    assert task.done()
    assert not task.cancelled()
    assert session.prompted == 1


async def test_console_does_not_hang_when_shutdown_is_already_set(context) -> None:
    context.shutdown.set()
    console = Console(context, CommandRegistry(), session=SilentSession())
    await asyncio.wait_for(console.run(), timeout=2.0)


async def test_console_dispatches_a_command_then_keeps_reading(context) -> None:
    class TypedSession:
        def __init__(self) -> None:
            self.lines = ["/stop", ""]
            self.prompted = 0

        async def prompt_async(self, message: str = "") -> str:
            self.prompted += 1
            if not self.lines:
                await asyncio.sleep(60)
                return ""
            return self.lines.pop(0)

    from mwrc.commands.stop import StopCommand

    registry = CommandRegistry()
    registry.register(StopCommand())
    session = TypedSession()
    console = Console(context, registry, session=session)
    task = asyncio.create_task(console.run())
    await asyncio.wait_for(task, timeout=2.0)
    assert context.shutdown.is_set()


async def test_eof_at_the_prompt_ends_the_loop_and_logs(context) -> None:
    session = EofSession()
    messages: list[str] = []
    handler = logger.add(lambda m: messages.append(m.record["message"]), level="INFO")
    try:
        await asyncio.wait_for(
            Console(context, CommandRegistry(), session=session).run(), timeout=2.0
        )
    finally:
        logger.remove(handler)
    assert session.prompted == 1
    assert "end of console input" in messages


async def test_console_survives_a_raising_command(context) -> None:
    from mwrc.commands.base import BaseCommand

    class Broken(BaseCommand):
        command = "broken"

        async def handle(self, text: str, context) -> None:
            raise RuntimeError("boom")

    from mwrc.commands.stop import StopCommand

    registry = CommandRegistry()
    registry.register(Broken())
    registry.register(StopCommand())
    lines = ["/broken", "/stop"]

    class TypedSession:
        async def prompt_async(self, message: str = "") -> str:
            if not lines:
                await asyncio.sleep(60)
                return ""
            return lines.pop(0)

    console = Console(context, registry, session=TypedSession())
    await asyncio.wait_for(console.run(), timeout=2.0)
    assert context.shutdown.is_set()


def test_ctrl_c_at_the_prompt_is_never_reported_as_never_retrieved(context) -> None:
    """Ctrl-C completes the prompt task with KeyboardInterrupt and asyncio must not report it.

    The exception is set on the prompt task and then tears down the loop before
    ``_read_one`` can look at its result, so this needs a loop of its own: the
    tear-down would kill the loop pytest-asyncio runs the test on. That is also why
    ``cli.main`` catches the escaping KeyboardInterrupt instead of ``_read_one``
    handling it.
    """
    session = KeyboardInterruptSession()
    reports: list[str] = []
    outcome: list[str] = []

    def drive() -> None:
        loop = asyncio.new_event_loop()
        loop.set_exception_handler(lambda _loop, ctx: reports.append(str(ctx.get("message", ""))))
        try:
            loop.run_until_complete(Console(context, CommandRegistry(), session=session).run())
            outcome.append("returned")
        except KeyboardInterrupt:
            outcome.append("escaped-to-cli-main")
        finally:
            pending = asyncio.all_tasks(loop)
            for task in pending:
                task.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            loop.close()

    thread = threading.Thread(target=drive)
    thread.start()
    thread.join(10)
    assert not thread.is_alive(), "the console did not stop after Ctrl-C"
    gc.collect()  # Future.__del__ is what reports a never-retrieved exception

    assert session.prompted == 1
    assert outcome == ["escaped-to-cli-main"]
    assert reports == []


def test_the_completer_offers_command_names() -> None:
    from prompt_toolkit.document import Document

    from mwrc.commands.base import CommandRegistry
    from mwrc.console import CommandCompleter

    registry = CommandRegistry()

    class Demo:
        command = "dump"
        description = "d"
        usage = ""

    registry.register(Demo())  # type: ignore[arg-type]
    completer = CommandCompleter(registry)
    document = Document("/du", cursor_position=3)
    result = next(iter(completer.get_completions(document, None)), None)
    assert result is not None
    assert result.text == "/dump"
    assert next(iter(completer.get_completions(Document("hello"), None)), None) is None


async def test_the_completer_survives_the_async_path_a_real_tab_press_takes() -> None:
    from prompt_toolkit.completion import CompleteEvent, Completer
    from prompt_toolkit.document import Document

    from mwrc.console import CommandCompleter

    registry = CommandRegistry()

    class Demo:
        command = "dump"
        description = "d"
        usage = ""

    registry.register(Demo())  # type: ignore[arg-type]
    completer = CommandCompleter(registry)
    assert isinstance(completer, Completer)
    document = Document("/du", cursor_position=3)
    async for completion in completer.get_completions_async(document, CompleteEvent()):
        assert completion.text == "/dump"
        break
    else:
        raise AssertionError("the async path yielded no completion")
