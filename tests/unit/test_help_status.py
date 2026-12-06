from __future__ import annotations

from loguru import logger

from mwrc.commands import BUILTIN_COMMANDS
from mwrc.commands.base import CommandRegistry


def build_registry(context) -> CommandRegistry:
    registry = CommandRegistry()
    for command_type in BUILTIN_COMMANDS:
        registry.register(command_type())
    context.state["registry"] = registry
    return registry


def capture() -> tuple[list[str], int]:
    lines: list[str] = []
    handler = logger.add(lambda message: lines.append(message.record["message"]), level="INFO")
    return lines, handler


async def test_help_lists_every_command_with_its_description(context) -> None:
    registry = build_registry(context)
    lines, handler = capture()
    try:
        await registry.dispatch("/help", context)
    finally:
        logger.remove(handler)
    assert len(lines) == len(registry.names())
    assert any(line.startswith("/dump: ") for line in lines)
    assert any(line.startswith("/status: ") for line in lines)


async def test_help_with_a_name_shows_usage(context) -> None:
    registry = build_registry(context)
    lines, handler = capture()
    try:
        await registry.dispatch("/help dump", context)
    finally:
        logger.remove(handler)
    assert lines[0].startswith("/dump: ")
    assert lines[1] == f"usage: {registry.get('dump').usage}"


async def test_help_unknown_command_warns(context) -> None:
    registry = build_registry(context)
    lines, handler = capture()
    try:
        await registry.dispatch("/help nope", context)
    finally:
        logger.remove(handler)
    assert any("unknown command /nope" in line for line in lines)


async def test_status_reports_the_connected_client_and_redacted_token(context) -> None:
    from mwrc.commands.status import StatusCommand

    registry = build_registry(context)
    context.active_client = object()
    lines, handler = capture()
    try:
        await registry.dispatch("/status", context)
    finally:
        logger.remove(handler)
    joined = "\n".join(lines)
    assert "client: connected" in joined
    assert f"ws://{context.config.host}:{context.config.port}" in joined
    assert "uptime: " in joined
    assert "latency: " in joined
    assert "plugins: server" in joined
    assert context.config.token[:4] in joined
    assert context.config.token not in joined
    assert StatusCommand.command == "status"
