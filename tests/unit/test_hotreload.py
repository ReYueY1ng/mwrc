from __future__ import annotations

import json
import textwrap
from pathlib import Path

import pytest

from mwrc import hotreload

BUILD_STUB = textwrap.dedent(
    """
    import sys
    from pathlib import Path

    here = Path(__file__).resolve().parent.parent
    parts = sorted((here / "src" / "lua").glob("*.lua"))
    body = "-- built\\n" + "".join(part.read_text(encoding="utf-8") for part in parts)
    target = here / "client.lua"
    tmp = target.with_suffix(".tmp")
    tmp.write_text(body, encoding="utf-8")
    tmp.replace(target)
    print(f"bundled {len(parts)} parts")
    """
)

FAILING_BUILD = "import sys\nsys.exit(3)\n"


@pytest.fixture
def plugin_root(context) -> Path:
    context.paths.plugin_dir.mkdir(parents=True)
    hotreload.reset_watch_state()
    return context.paths.plugin_dir


def make_lua_plugin(root: Path, name: str = "LuaPlugin", build: str = BUILD_STUB) -> Path:
    folder = root / name
    (folder / "src" / "lua").mkdir(parents=True)
    (folder / "tools").mkdir()
    (folder / "src" / "lua" / "00_util.lua").write_text("return 1\n", encoding="utf-8")
    (folder / "tools" / "build_client.py").write_text(build, encoding="utf-8")
    (folder / "manifest.json").write_text(
        json.dumps({"name": name, "type": "both", "enabled": True}), encoding="utf-8"
    )
    return folder


def test_classifier_recognizes_lua_sources(plugin_root: Path) -> None:
    folder = make_lua_plugin(plugin_root)
    nested = folder / "src" / "lua" / "nested" / "extra.lua"
    nested.parent.mkdir()
    nested.write_text("-- nested\n", encoding="utf-8")
    assert hotreload._identify_plugin(folder / "src" / "lua" / "00_util.lua") == (
        "LuaPlugin",
        hotreload.KIND_LUA_SRC,
    )
    assert hotreload._identify_plugin(nested) == ("LuaPlugin", hotreload.KIND_LUA_SRC)
    assert hotreload._identify_plugin(folder / "client.lua") == (
        "LuaPlugin",
        hotreload.KIND_FOLDER,
    )
    assert hotreload._identify_plugin(folder / "src" / "lua" / "notes.txt") == (None, None)


def test_plugin_without_build_script_ignores_src_lua(plugin_root: Path) -> None:
    folder = plugin_root / "Plain"
    (folder / "src" / "lua").mkdir(parents=True)
    source = folder / "src" / "lua" / "thing.lua"
    source.write_text("return 1\n", encoding="utf-8")
    assert hotreload._identify_plugin(source) == (None, None)


def test_build_produces_the_client_bundle(plugin_root: Path) -> None:
    folder = make_lua_plugin(plugin_root)
    assert hotreload._build_client_bundle("LuaPlugin", str(folder)) is True
    assert "return 1" in (folder / "client.lua").read_text(encoding="utf-8")
    assert hotreload._is_self_written_client(str(folder / "client.lua"))


def test_build_failure_keeps_the_old_bundle(plugin_root: Path) -> None:
    folder = make_lua_plugin(plugin_root)
    (folder / "client.lua").write_text("-- previous\n", encoding="utf-8")
    (folder / "tools" / "build_client.py").write_text(FAILING_BUILD, encoding="utf-8")
    assert hotreload._build_client_bundle("LuaPlugin", str(folder)) is False
    assert (folder / "client.lua").read_text(encoding="utf-8") == "-- previous\n"


def test_missing_build_script_is_reported(plugin_root: Path) -> None:
    from loguru import logger

    folder = plugin_root / "NoBuild"
    (folder / "src" / "lua").mkdir(parents=True)
    messages: list[str] = []
    handler = logger.add(lambda m: messages.append(str(m)), level="ERROR")
    try:
        assert hotreload._build_client_bundle("NoBuild", str(folder)) is False
    finally:
        logger.remove(handler)
    assert any("Build script not found" in line for m in messages for line in [m])


def test_repo_relative_folder_still_finds_the_script(
    context, plugin_root: Path, monkeypatch
) -> None:
    folder = make_lua_plugin(plugin_root)
    relative = folder.relative_to(context.paths.root)
    monkeypatch.chdir(context.paths.root)
    assert hotreload._build_client_bundle("LuaPlugin", str(relative)) is True
    assert (folder / "client.lua").exists()


def test_self_written_bundle_is_not_reloaded_again(plugin_root: Path) -> None:
    folder = make_lua_plugin(plugin_root)
    hotreload._build_client_bundle("LuaPlugin", str(folder))
    assert hotreload._is_self_written_client(str(folder / "client.lua")) is True
    (folder / "client.lua").write_text("-- edited by hand\n", encoding="utf-8")
    assert hotreload._is_self_written_client(str(folder / "client.lua")) is False


def test_disabled_paths_are_never_classified(plugin_root: Path) -> None:
    folder = make_lua_plugin(plugin_root, name="Off.disabled")
    assert hotreload._identify_plugin(folder / "client.lua") == (None, None)


def test_paths_outside_the_plugin_dir_are_ignored(plugin_root: Path, tmp_path: Path) -> None:
    outside = tmp_path / "elsewhere" / "x.py"
    outside.parent.mkdir()
    outside.write_text("", encoding="utf-8")
    assert hotreload._identify_plugin(outside) == (None, None)


async def test_src_edit_rebuilds_then_reloads_only_the_client(context, plugin_root: Path) -> None:
    folder = make_lua_plugin(plugin_root)
    calls: list[tuple[str, object]] = []

    class ClientStub:
        async def reload(self, name, folder_path=None):
            calls.append(("client-reload", name))
            return True

        async def unload(self, name):
            calls.append(("client-unload", name))
            return True

    class ServerStub:
        def __init__(self) -> None:
            self.loaded: dict[str, object] = {}

        def reload(self, name):
            calls.append(("server-reload", name))

        def load(self, name):
            calls.append(("server-load", name))

        def unload(self, name):
            calls.append(("server-unload", name))

    context.client_plugins = ClientStub()
    context.plugins = ServerStub()
    hotreload.reset_watch_state()
    source = folder / "src" / "lua" / "00_util.lua"
    source.write_text("return 2\n", encoding="utf-8")
    await hotreload._handle_change(hotreload.Change.modified, str(source))
    assert calls == [("client-reload", "LuaPlugin")]
    assert "-- built" in (folder / "client.lua").read_text(encoding="utf-8")
    assert hotreload._suppress_count == 0


async def test_deleted_plugin_unloads_both_halves(context, plugin_root: Path) -> None:
    folder = make_lua_plugin(plugin_root)
    calls: list[tuple[str, object]] = []

    class ClientStub:
        async def reload(self, name, folder_path=None):
            return True

        async def unload(self, name):
            calls.append(("client-unload", name))
            return True

    class ServerStub:
        def __init__(self) -> None:
            self.loaded = {"LuaPlugin": object()}

        def unload(self, name):
            calls.append(("server-unload", name))

    context.client_plugins = ClientStub()
    context.plugins = ServerStub()
    hotreload.reset_watch_state()
    folder.joinpath("client.lua").write_text("", encoding="utf-8")
    await hotreload._handle_change(hotreload.Change.deleted, str(folder / "client.lua"))
    assert calls == [("server-unload", "LuaPlugin"), ("client-unload", "LuaPlugin")]


async def test_suppression_swallows_events(context, plugin_root: Path) -> None:
    folder = make_lua_plugin(plugin_root)
    calls: list[str] = []

    class ClientStub:
        async def reload(self, name, folder_path=None):
            calls.append(name)
            return True

        async def unload(self, name):
            return True

    context.client_plugins = ClientStub()
    context.plugins = type("S", (), {"loaded": {}})()
    hotreload.reset_watch_state()
    with hotreload.suppression():
        await hotreload._handle_change(hotreload.Change.modified, str(folder / "client.lua"))
    assert calls == []


def test_suppress_and_unsuppress_are_balanced() -> None:
    hotreload.reset_watch_state()
    start = hotreload._suppress_count
    with hotreload.suppression():
        assert hotreload._suppress_count == start + 1
    assert hotreload._suppress_count == start


def test_a_custom_entry_file_is_recognized(plugin_root: Path) -> None:
    folder = plugin_root / "Custom"
    folder.mkdir()
    (folder / "manifest.json").write_text(
        json.dumps({"name": "Custom", "type": "server", "entry": "plugin.py"}),
        encoding="utf-8",
    )
    (folder / "plugin.py").write_text("", encoding="utf-8")
    assert hotreload._identify_plugin(folder / "plugin.py") == ("Custom", hotreload.KIND_FOLDER)


def test_a_sibling_module_in_the_plugin_folder_is_recognized(plugin_root: Path) -> None:
    folder = plugin_root / "Pkg"
    folder.mkdir()
    (folder / "manifest.json").write_text(
        json.dumps({"name": "Pkg", "type": "server", "entry": "main.py"}), encoding="utf-8"
    )
    (folder / "main.py").write_text("", encoding="utf-8")
    (folder / "helper.py").write_text("", encoding="utf-8")
    assert hotreload._identify_plugin(folder / "helper.py") == ("Pkg", hotreload.KIND_FOLDER)


def test_a_deleted_flat_plugin_is_recognized(plugin_root: Path) -> None:
    target = plugin_root / "gone.py"
    assert hotreload._identify_plugin(target) == ("gone", hotreload.KIND_FLAT)


def test_a_deleted_folder_plugin_maps_back_to_its_manifest_name(context, plugin_root: Path) -> None:
    folder = plugin_root / "DirName"
    folder.mkdir()
    (folder / "manifest.json").write_text(
        json.dumps({"name": "ManifestName", "type": "server"}), encoding="utf-8"
    )
    (folder / "server.py").write_text("", encoding="utf-8")

    class Plugin:
        name = "ManifestName"

    Plugin.folder = folder
    plugin = Plugin()

    class ServerStub:
        def __init__(self) -> None:
            self.loaded = {"ManifestName": plugin}

    context.plugins = ServerStub()
    assert hotreload._identify_plugin(folder) == ("ManifestName", hotreload.KIND_FOLDER)
