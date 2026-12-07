"""Hot reload of folder plugins whose client bundle is built from ``src/lua``.

Ported from ``origin/main``'s ``tests/test_hotreload_paths.py``. The new core
watches with ``watchfiles.awatch`` instead of a watchdog observer, so this suite
drives ``mwrc.hotreload._handle_change`` directly and asserts the behaviour each
filesystem event must produce, rather than re-testing the observer library.
The build script is a local stub (``tests/fixtures/build_client_stub.py``): the
real one lives in the plugins repo and the core must not reach into it.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, cast

import pytest
from loguru import logger

from mwrc import hotreload
from mwrc.context import AppContext

REPO_ROOT = Path(__file__).resolve().parents[2]
BUILD_STUB = REPO_ROOT / "tests" / "fixtures" / "build_client_stub.py"


def _stub_build(folder: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(folder / hotreload.BUILD_SCRIPT)],
        cwd=folder,
        capture_output=True,
        text=True,
        timeout=120,
    )


def make_plugin(plugins_dir: Path, name: str = "LuaFolder") -> Path:
    folder = plugins_dir / name
    parts = folder.joinpath(*hotreload.LUA_SRC_PARTS)
    parts.mkdir(parents=True)
    (parts / "00_util.lua").write_text("return 1\n", encoding="utf-8")
    nested = parts / "nested"
    nested.mkdir()
    (nested / "extra.lua").write_text("return 2\n", encoding="utf-8")
    script = folder / hotreload.BUILD_SCRIPT
    script.parent.mkdir(parents=True)
    shutil.copy2(BUILD_STUB, script)
    (folder / "manifest.json").write_text(
        json.dumps({"name": name, "type": "client", "enabled": True}), encoding="utf-8"
    )
    return folder


@pytest.fixture
def plugin_root(context: AppContext) -> Iterator[Path]:
    root = context.paths.plugin_dir
    root.mkdir(parents=True)
    hotreload.reset_watch_state()
    yield root
    hotreload.reset_watch_state()


@pytest.fixture
def plugin(plugin_root: Path) -> Path:
    folder = make_plugin(plugin_root)
    built = _stub_build(folder)
    assert built.returncode == 0, built.stdout + built.stderr
    return folder


class _Record:
    def __init__(self) -> None:
        self.reloads: list[tuple[str, str]] = []
        self.unloads: list[str] = []
        self.server_reloads: list[str] = []
        self.server_unloads: list[str] = []
        self.server_loads: list[str] = []

    def bundle_bytes(self, index: int = 0) -> bytes:
        return Path(self.reloads[index][1], "client.lua").read_bytes()


class _ClientStub:
    def __init__(self, record: _Record) -> None:
        self._record = record

    async def reload(self, name: str, folder_path: str | Path | None = None) -> bool:
        self._record.reloads.append((name, str(folder_path or "")))
        return True

    async def unload(self, name: str) -> bool:
        self._record.unloads.append(name)
        return True


class _ServerStub:
    def __init__(self, record: _Record, loaded: dict[str, object] | None = None) -> None:
        self._record = record
        self.loaded = loaded or {}

    def is_enabled(self, name: str, manifest: object = None) -> bool:
        enabled = getattr(manifest, "enabled", True)
        return bool(enabled)

    def reload(self, name: str) -> None:
        self._record.server_reloads.append(name)

    def load(self, name: str) -> None:
        self._record.server_loads.append(name)

    def unload(self, name: str) -> None:
        self._record.server_unloads.append(name)


@pytest.fixture
def records(context: AppContext) -> _Record:
    state = _Record()
    context.client_plugins = cast(Any, _ClientStub(state))
    context.plugins = cast(Any, _ServerStub(state))
    return state


@contextmanager
def captured_logs(pattern: str, level: str = "ERROR") -> Iterator[list[str]]:
    messages: list[str] = []

    def sink(message: object) -> None:
        text = str(message)
        if pattern in text:
            messages.append(text)

    handler = logger.add(sink, level=level)
    try:
        yield messages
    finally:
        logger.remove(handler)


def test_classifier_recognizes_lua_sources(plugin: Path) -> None:
    parts = plugin.joinpath(*hotreload.LUA_SRC_PARTS)
    assert hotreload._identify_plugin(str(parts / "00_util.lua")) == (
        "LuaFolder",
        hotreload.KIND_LUA_SRC,
    )
    assert hotreload._identify_plugin(str(parts / "nested" / "extra.lua")) == (
        "LuaFolder",
        hotreload.KIND_LUA_SRC,
    )
    assert hotreload._identify_plugin(str(plugin / "client.lua")) == (
        "LuaFolder",
        hotreload.KIND_FOLDER,
    )
    notes = parts / "notes.txt"
    notes.write_text("not lua\n", encoding="utf-8")
    assert hotreload._identify_plugin(str(notes)) == (None, None)


def test_plugin_without_build_script_ignores_src_lua(plugin_root: Path) -> None:
    folder = plugin_root / "PlainPlugin"
    parts = folder.joinpath(*hotreload.LUA_SRC_PARTS)
    parts.mkdir(parents=True)
    source = parts / "thing.lua"
    source.write_text("return 1\n", encoding="utf-8")
    assert hotreload._identify_plugin(str(source)) == (None, None)


def test_the_build_script_is_the_tracked_stub(plugin: Path) -> None:
    assert str(hotreload.BUILD_SCRIPT) == "tools/build_client.py"
    assert list(hotreload.LUA_SRC_PARTS) == ["src", "lua"]
    copied = (plugin / hotreload.BUILD_SCRIPT).read_text(encoding="utf-8")
    assert copied == BUILD_STUB.read_text(encoding="utf-8")


async def test_src_edit_builds_before_one_client_send(plugin: Path, records: _Record) -> None:
    source = plugin.joinpath(*hotreload.LUA_SRC_PARTS) / "00_util.lua"
    marker = b"-- rebuilt marker 5f0c1e\n"
    source.write_bytes(source.read_bytes() + marker)

    await hotreload._handle_change(hotreload.Change.modified, str(source))

    assert [name for name, _ in records.reloads] == ["LuaFolder"]
    assert marker in records.bundle_bytes()
    assert records.bundle_bytes() == (plugin / "client.lua").read_bytes()
    assert hotreload._is_self_written_client(str(plugin / "client.lua"))
    assert records.server_reloads == []
    assert records.server_loads == []
    assert records.unloads == []
    assert hotreload._suppress_count == 0


async def test_generated_client_event_is_not_reloaded_again(plugin: Path, records: _Record) -> None:
    source = plugin.joinpath(*hotreload.LUA_SRC_PARTS) / "00_util.lua"
    source.write_bytes(source.read_bytes() + b"-- one edit\n")
    await hotreload._handle_change(hotreload.Change.modified, str(source))
    assert len(records.reloads) == 1

    hotreload._debounce.clear()
    generated = plugin / "client.lua"
    await hotreload._handle_change(hotreload.Change.added, str(generated))
    hotreload._debounce.clear()
    await hotreload._handle_change(hotreload.Change.modified, str(generated))
    assert len(records.reloads) == 1
    assert records.server_reloads == []


async def test_a_hand_edited_client_is_reloaded(plugin: Path, records: _Record) -> None:
    source = plugin.joinpath(*hotreload.LUA_SRC_PARTS) / "00_util.lua"
    source.write_bytes(source.read_bytes() + b"-- one edit\n")
    await hotreload._handle_change(hotreload.Change.modified, str(source))
    assert len(records.reloads) == 1

    hotreload._debounce.clear()
    (plugin / "client.lua").write_text("-- hand edited\n", encoding="utf-8")
    await hotreload._handle_change(hotreload.Change.modified, str(plugin / "client.lua"))
    assert len(records.reloads) == 2


async def test_a_second_event_inside_the_debounce_window_is_dropped(
    plugin: Path, records: _Record
) -> None:
    source = plugin.joinpath(*hotreload.LUA_SRC_PARTS) / "00_util.lua"
    source.write_bytes(source.read_bytes() + b"-- first\n")
    await hotreload._handle_change(hotreload.Change.modified, str(source))
    source.write_bytes(source.read_bytes() + b"-- second\n")
    await hotreload._handle_change(hotreload.Change.modified, str(source))

    assert len(records.reloads) == 1
    hotreload._debounce.clear()
    await hotreload._handle_change(hotreload.Change.modified, str(source))
    assert len(records.reloads) == 2


async def test_build_failure_keeps_old_client_and_sends_nothing(
    plugin: Path, records: _Record
) -> None:
    client = plugin / "client.lua"
    old = client.read_bytes()
    source = plugin.joinpath(*hotreload.LUA_SRC_PARTS) / "00_util.lua"

    with captured_logs("Build failed") as messages:
        source.write_text("local = = broken\n", encoding="utf-8")
        await hotreload._handle_change(hotreload.Change.modified, str(source))

    assert client.read_bytes() == old
    assert records.reloads == []
    assert records.server_reloads == []
    assert messages, "a failed build must be logged at ERROR"
    assert "keeping existing client.lua" in messages[0]
    assert hotreload._suppress_count == 0


async def test_disabled_plugin_skips_the_lua_rebuild(plugin: Path, records: _Record) -> None:
    (plugin / "manifest.json").write_text(
        json.dumps({"name": "LuaFolder", "type": "client", "enabled": False}), encoding="utf-8"
    )
    client = plugin / "client.lua"
    before = client.read_bytes()
    source = plugin.joinpath(*hotreload.LUA_SRC_PARTS) / "00_util.lua"
    source.write_bytes(source.read_bytes() + b"-- disabled probe\n")

    await hotreload._handle_change(hotreload.Change.modified, str(source))

    assert client.read_bytes() == before
    assert records.reloads == []


def test_build_runs_when_the_plugin_folder_is_repo_relative(
    context: AppContext, plugin: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    relative = plugin.relative_to(context.paths.root)
    client = plugin / "client.lua"
    before = client.read_bytes()
    source = plugin.joinpath(*hotreload.LUA_SRC_PARTS) / "00_util.lua"
    source.write_bytes(source.read_bytes() + b"-- relative path probe\n")

    monkeypatch.chdir(context.paths.root)
    assert hotreload._build_client_bundle("LuaFolder", str(relative)) is True
    assert client.read_bytes() != before


def test_missing_build_script_is_reported_without_a_traceback(plugin_root: Path) -> None:
    folder = plugin_root / "NoBuild"
    folder.joinpath(*hotreload.LUA_SRC_PARTS).mkdir(parents=True)
    with captured_logs("Build script not found") as messages:
        assert hotreload._build_client_bundle("NoBuild", str(folder)) is False
    assert messages, "a missing build script must be logged at ERROR"
    assert "build_client.py" in messages[0]


def test_failing_build_script_exit_code_keeps_the_client(plugin: Path) -> None:
    (plugin / "client.lua").write_text("-- previous\n", encoding="utf-8")
    (plugin / hotreload.BUILD_SCRIPT).write_text("import sys\nsys.exit(3)\n", encoding="utf-8")
    with captured_logs("Build failed") as messages:
        assert hotreload._build_client_bundle("LuaFolder", str(plugin)) is False
    assert (plugin / "client.lua").read_text(encoding="utf-8") == "-- previous\n"
    assert any("exit 3" in message for message in messages)


async def test_the_server_half_is_untouched_by_a_src_edit(plugin: Path, records: _Record) -> None:
    source = plugin.joinpath(*hotreload.LUA_SRC_PARTS) / "nested" / "extra.lua"
    source.write_bytes(source.read_bytes() + b"-- nested edit\n")

    assert hotreload._identify_plugin(str(source)) == ("LuaFolder", hotreload.KIND_LUA_SRC)
    await hotreload._handle_change(hotreload.Change.modified, str(source))

    assert records.server_reloads == []
    assert records.server_unloads == []
    assert len(records.reloads) == 1
