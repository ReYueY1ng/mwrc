from __future__ import annotations

import json
import shutil
import textwrap
from pathlib import Path
from types import SimpleNamespace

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


def test_a_symlinked_plugin_folder_is_classified(plugin_root: Path, tmp_path: Path) -> None:
    checkout = tmp_path / "checkout"
    folder = make_lua_plugin(checkout, name="Linked")
    (folder / "manifest.json").write_text(
        json.dumps({"name": "Linked", "type": "client"}), encoding="utf-8"
    )
    link = plugin_root / "linked"
    link.symlink_to(folder, target_is_directory=True)
    # watchfiles reports events under the watched path, so the link, not the target.
    assert hotreload._identify_plugin(link / "client.lua") == (
        "Linked",
        hotreload.KIND_FOLDER,
    )
    assert hotreload._identify_plugin(link / "src" / "lua" / "00_util.lua") == (
        "Linked",
        hotreload.KIND_LUA_SRC,
    )
    assert hotreload._folder_for(link / "client.lua") == link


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

        def is_enabled(self, name, manifest=None):
            return bool(manifest.enabled) if manifest is not None else True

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
            self.loaded = {"LuaPlugin": SimpleNamespace(folder=folder)}

        def unload(self, name):
            calls.append(("server-unload", name))

    context.client_plugins = ClientStub()
    context.plugins = ServerStub()
    hotreload.reset_watch_state()
    shutil.rmtree(folder)
    await hotreload._handle_change(hotreload.Change.deleted, str(folder))
    assert calls == [("server-unload", "LuaPlugin"), ("client-unload", "LuaPlugin")]


def make_both_plugin(root: Path, name: str = "Both") -> Path:
    folder = root / name
    folder.mkdir()
    (folder / "manifest.json").write_text(
        json.dumps({"name": name, "type": "both", "enabled": True}), encoding="utf-8"
    )
    (folder / "server.py").write_text(
        "from mwrc.api import BasePlugin\n\n\nclass BothPlugin(BasePlugin):\n    pass\n",
        encoding="utf-8",
    )
    (folder / "client.lua").write_text("return {}\n", encoding="utf-8")
    return folder


def both_stubs(context, name: str = "Both"):
    calls: list[tuple[str, object]] = []

    class ClientStub:
        async def reload(self, plugin_name, folder_path=None):
            calls.append(("client-reload", plugin_name))
            return True

        async def unload(self, plugin_name):
            calls.append(("client-unload", plugin_name))
            return True

    class ServerStub:
        def __init__(self) -> None:
            self.loaded = {name: SimpleNamespace(manifest=None, enabled=True)}

        def is_enabled(self, plugin_name, manifest=None):
            return bool(manifest.enabled) if manifest is not None else True

        def reload(self, plugin_name):
            calls.append(("server-reload", plugin_name))

        def load(self, plugin_name):
            calls.append(("server-load", plugin_name))

        def unload(self, plugin_name):
            calls.append(("server-unload", plugin_name))

    context.client_plugins = ClientStub()
    context.plugins = ServerStub()
    return calls


async def test_an_atomic_client_save_reloads_once_without_unloading(
    context, plugin_root: Path
) -> None:
    folder = make_both_plugin(plugin_root)
    calls = both_stubs(context)
    hotreload.reset_watch_state()
    client = folder / "client.lua"
    client.write_text("return {changed = true}\n", encoding="utf-8")
    await hotreload._handle_batch(
        {(hotreload.Change.deleted, str(client)), (hotreload.Change.added, str(client))}
    )
    assert calls == [("client-reload", "Both")]


async def test_an_atomic_server_save_reloads_once_without_unloading(
    context, plugin_root: Path
) -> None:
    folder = make_both_plugin(plugin_root)
    calls = both_stubs(context)
    hotreload.reset_watch_state()
    server = folder / "server.py"
    server.write_text(
        "from mwrc.api import BasePlugin\n\n\nclass BothPlugin(BasePlugin):\n    x = 1\n",
        encoding="utf-8",
    )
    await hotreload._handle_batch(
        {(hotreload.Change.deleted, str(server)), (hotreload.Change.added, str(server))}
    )
    assert calls == [("server-reload", "Both")]


async def test_a_server_edit_does_not_touch_the_client_half(context, plugin_root: Path) -> None:
    folder = make_both_plugin(plugin_root)
    calls = both_stubs(context)
    hotreload.reset_watch_state()
    server = folder / "server.py"
    server.write_text(
        "from mwrc.api import BasePlugin\n\n\nclass BothPlugin(BasePlugin):\n    y = 2\n",
        encoding="utf-8",
    )
    await hotreload._handle_change(hotreload.Change.modified, str(server))
    assert calls == [("server-reload", "Both")]


async def test_a_deleted_client_source_unloads_only_the_client_half(
    context, plugin_root: Path
) -> None:
    folder = make_both_plugin(plugin_root)
    calls = both_stubs(context)
    hotreload.reset_watch_state()
    client = folder / "client.lua"
    client.unlink()
    await hotreload._handle_change(hotreload.Change.deleted, str(client))
    assert calls == [("client-unload", "Both")]


async def test_a_manifest_enabled_false_unloads_both_halves(context, plugin_root: Path) -> None:
    folder = make_both_plugin(plugin_root)
    calls = both_stubs(context)
    plugin = SimpleNamespace(manifest=hotreload._load_manifest(folder), enabled=True)
    context.plugins.loaded["Both"] = plugin
    hotreload.reset_watch_state()
    manifest = folder / "manifest.json"
    manifest.write_text(
        json.dumps({"name": "Both", "type": "both", "enabled": False}), encoding="utf-8"
    )
    await hotreload._handle_change(hotreload.Change.modified, str(manifest))
    assert calls == [("server-unload", "Both"), ("client-unload", "Both")]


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


def test_watch_debounce_comes_from_config(context) -> None:
    context.config.hotreload_debounce_ms = 123
    assert hotreload._debounce_ms() == 123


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
    shutil.rmtree(folder)
    assert hotreload._identify_plugin(folder) == ("ManifestName", hotreload.KIND_FOLDER)


MIRRORING_PLUGIN = textwrap.dedent(
    """
    import json
    from pathlib import Path

    from mwrc.api import BasePlugin, suppress_hot_reload


    def _mirror(enabled):
        path = Path(__file__).with_name("manifest.json")
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("enabled") is enabled:
            return
        data["enabled"] = enabled
        with suppress_hot_reload():
            tmp = path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(data, indent=2) + "\\n", encoding="utf-8")
            tmp.replace(path)


    class Mirror(BasePlugin):
        def on_enable(self):
            _mirror(True)

        def on_disable(self):
            _mirror(False)
    """
)


def make_mirroring_plugin(root: Path, name: str = "Mirror") -> Path:
    folder = root / name
    folder.mkdir()
    (folder / "manifest.json").write_text(
        json.dumps({"name": name, "type": "server", "enabled": False}), encoding="utf-8"
    )
    (folder / "server.py").write_text(MIRRORING_PLUGIN, encoding="utf-8")
    return folder


async def test_pm_enable_of_a_self_mirroring_plugin_does_not_loop(
    context, plugin_root: Path
) -> None:
    from mwrc.client_plugins import ClientPluginManager
    from mwrc.commands import register_builtin
    from mwrc.commands.base import CommandRegistry
    from mwrc.pluginmgr import PluginManager

    register_builtin(registry := CommandRegistry(), context)
    context.state["registry"] = registry
    manager = PluginManager(context)
    context.plugins = manager
    context.client_plugins = ClientPluginManager(context)
    folder = make_mirroring_plugin(plugin_root)

    await registry.dispatch("/pm enable Mirror", context)
    assert "Mirror" in manager.loaded
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["enabled"] is True

    hotreload.reset_watch_state()
    await hotreload._handle_change(hotreload.Change.modified, str(folder / "manifest.json"))
    plugin = manager.loaded["Mirror"]

    for _ in range(5):
        hotreload._debounce.clear()
        await hotreload._handle_change(hotreload.Change.modified, str(folder / "manifest.json"))
        assert manager.loaded.get("Mirror") is plugin
        assert plugin.enabled is True

    assert json.loads((folder / "manifest.json").read_text(encoding="utf-8"))["enabled"] is True
