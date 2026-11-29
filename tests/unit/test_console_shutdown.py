from __future__ import annotations

import asyncio

from mwrc.commands.base import CommandRegistry
from mwrc.console import Console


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
