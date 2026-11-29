from __future__ import annotations

import pytest

import mwrc.api as api

EXPECTED = {
    "BasePlugin",
    "ClientNotConnectedError",
    "host_loop",
    "logger",
    "send",
    "send_remote_event",
    "subscribe",
    "suppress_hot_reload",
    "unsubscribe",
}


def test_exactly_the_nine_public_names() -> None:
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
