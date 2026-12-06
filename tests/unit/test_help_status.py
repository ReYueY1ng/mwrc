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


async def test_reload_config_applies_live_keys_only(paths, context) -> None:
    import json

    from loguru import logger

    from mwrc.commands.reloadconfig import ReloadConfigCommand
    from mwrc.config import AppConfig
    from mwrc.context import init_context, reset_context

    reset_context()
    config = AppConfig(token="old", port=11455, allowed_origins=[])
    context = init_context(config, paths)
    paths.config_file.write_text(
        json.dumps(
            {
                "token": "new",
                "port": 19999,
                "allowed_origins": ["http://192.168.1.5:3000"],
            }
        ),
        encoding="utf-8",
    )
    messages: list[str] = []
    handler = logger.add(lambda m: messages.append(m.record["message"]), level="INFO")
    try:
        await ReloadConfigCommand().handle("", context)
    finally:
        logger.remove(handler)
    assert context.config.token == "new"
    assert context.config.allowed_origins == ["http://192.168.1.5:3000"]
    assert context.config.port == 11455, "host/port are restart-only"
    joined = "\n".join(messages)
    assert "applied token, allowed_origins" in joined
    reset_context()
