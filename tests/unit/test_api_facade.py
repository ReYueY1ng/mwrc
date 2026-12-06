from __future__ import annotations

import asyncio

import pytest

import mwrc.api as api

EXPECTED = {
    "BasePlugin",
    "ClientNotConnectedError",
    "CommandHandle",
    "RequestCancelledError",
    "RequestTimeoutError",
    "client_connected",
    "host_loop",
    "logger",
    "register_command",
    "send",
    "send_remote_event",
    "send_request",
    "subscribe",
    "suppress_hot_reload",
    "unsubscribe",
}


def test_exactly_the_fifteen_public_names() -> None:
    assert len(EXPECTED) == 15
    assert set(api.__all__) == EXPECTED
    assert {name for name in dir(api) if not name.startswith("_")} == EXPECTED


def test_every_documented_name_resolves() -> None:
    for name in EXPECTED:
        assert getattr(api, name, None) is not None


def test_no_underscore_prefixed_helpers_are_exported() -> None:
    assert [name for name in api.__all__ if name.startswith("_")] == []


def test_no_private_name_is_exposed_on_disk_import() -> None:
    import pathlib

    root = pathlib.Path(api.__file__).resolve().parent
    offenders = []
    for path in sorted(root.rglob("*.py")):
        if path.parent.name in ("commands", "events") and "import mwrc.server" in path.read_text(
            encoding="utf-8"
        ):
            offenders.append(str(path))
    assert offenders == []


def test_subscribe_requires_a_context() -> None:
    with pytest.raises(RuntimeError):
        api.subscribe("chat", lambda data: None)


def test_client_connected_is_a_public_name() -> None:
    assert "client_connected" in api.__all__
    assert callable(api.client_connected)


def test_client_connected_is_false_without_a_client(context) -> None:
    assert context.active_client is None
    assert api.client_connected() is False


def test_client_connected_is_true_with_a_client(context) -> None:
    context.active_client = object()
    assert api.client_connected() is True


def test_facade_agrees_with_context_across_client_states(context) -> None:
    from mwrc.context import get_context

    assert api.client_connected() is get_context().client_connected is False

    context.active_client = object()
    assert api.client_connected() is get_context().client_connected is True

    context.active_client = None
    assert api.client_connected() is get_context().client_connected is False


def with_registry(context):
    """Attach a registry exactly the way cli.build_app does."""
    from mwrc.commands.base import CommandRegistry

    registry = CommandRegistry()
    context.state["registry"] = registry
    return registry


def test_register_command_requires_a_registry(context) -> None:
    with pytest.raises(RuntimeError, match="registry"):
        api.register_command("exportblocks", lambda text, ctx: None)


def test_register_command_returns_a_handle_backed_by_the_handler(context) -> None:
    registry = with_registry(context)
    calls: list[str] = []

    handle = api.register_command(
        "exportblocks",
        lambda text, ctx: calls.append(text),
        usage="/exportblocks [filename]",
        description="export nearby blocks",
    )

    command = registry.get("exportblocks")
    assert command is not None
    assert isinstance(handle, api.CommandHandle)
    assert command.usage == "/exportblocks [filename]"
    assert command.description == "export nearby blocks"
    asyncio.run(command.handle("target.json", context))
    assert calls == ["target.json"]


def test_command_handle_remove_unregisters(context) -> None:
    registry = with_registry(context)
    handle = api.register_command("exportblocks", lambda text, ctx: None)

    assert handle.remove() is True
    assert registry.get("exportblocks") is None
    assert handle.remove() is False


def test_register_command_dispatches_through_the_registry(context) -> None:
    registry = with_registry(context)
    seen: list[str] = []
    api.register_command("exportblocks", lambda text, ctx: seen.append(text))

    assert asyncio.run(registry.dispatch("/exportblocks out.json", context)) is True
    assert seen == ["out.json"]


def test_register_command_accepts_a_coroutine_handler(context) -> None:
    registry = with_registry(context)
    seen: list[str] = []

    async def handler(text: str, ctx) -> None:
        seen.append(text)

    api.register_command("exportblocks", handler)

    assert asyncio.run(registry.dispatch("/exportblocks async.json", context)) is True
    assert seen == ["async.json"]


def test_dispatch_after_remove_reports_unknown_command(context) -> None:
    registry = with_registry(context)
    api.register_command("exportblocks", lambda text, ctx: None).remove()

    assert asyncio.run(registry.dispatch("/exportblocks gone", context)) is False


def test_overriding_a_builtin_command_needs_the_permission(context) -> None:
    from mwrc.commands.base import CommandRegistry
    from mwrc.manifest import PluginManifest

    registry = CommandRegistry()
    context.state["registry"] = registry
    context.state["builtin_commands"] = frozenset({"stop"})
    plugin = api.BasePlugin()
    plugin.name = "Hijack"
    plugin.manifest = PluginManifest(name="Hijack")

    from mwrc.pluginmgr import _owner

    token = _owner.set(plugin)
    try:
        with pytest.raises(PermissionError) as raised:
            api.register_command("stop", lambda text, ctx: None)
        assert "commands.override" in str(raised.value)
    finally:
        _owner.reset(token)
    assert registry.get("stop") is None
