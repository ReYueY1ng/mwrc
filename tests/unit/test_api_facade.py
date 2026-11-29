from __future__ import annotations

import pytest

import mwrc.api as api

EXPECTED = {
    "BasePlugin",
    "ClientNotConnectedError",
    "client_connected",
    "host_loop",
    "logger",
    "send",
    "send_remote_event",
    "subscribe",
    "suppress_hot_reload",
    "unsubscribe",
}


def test_exactly_the_ten_public_names() -> None:
    assert len(EXPECTED) == 10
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
