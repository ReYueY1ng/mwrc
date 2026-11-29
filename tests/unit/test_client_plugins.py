from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture
def stub_client(context):
    class Stub:
        def __init__(self) -> None:
            self.frames: list[dict[str, object]] = []

        async def send(self, frame: str) -> None:
            import json

            self.frames.append(json.loads(frame))

    sink = Stub()
    context.active_client = sink
    return sink


def write_client_plugin(root: Path, name: str, *, body: str = "return {}\n") -> Path:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "client.lua").write_text(body, encoding="utf-8")
    (folder / "manifest.json").write_text(
        f'{{"name": "{name}", "type": "client", "enabled": true}}', encoding="utf-8"
    )
    return folder


async def test_load_sends_a_LoadPlugin_envelope(context, stub_client) -> None:
    from mwrc.client_plugins import ClientPluginManager

    root = context.paths.plugin_dir
    root.mkdir(parents=True)
    write_client_plugin(root, "UI")
    manager = ClientPluginManager(context)
    assert await manager.load("UI") is True
    frame = stub_client.frames[0]
    assert frame["type"] == "LoadPlugin"
    assert frame["data"]["name"] == "UI"
    assert "return {}" in frame["data"]["scriptstr"]
    assert manager.loaded_names == {"UI"}


async def test_load_without_a_client_reports_failure(context) -> None:
    from mwrc.client_plugins import ClientPluginManager

    root = context.paths.plugin_dir
    root.mkdir(parents=True)
    write_client_plugin(root, "UI")
    context.active_client = None
    assert await ClientPluginManager(context).load("UI") is False


async def test_load_of_a_missing_plugin_reports_failure(context, stub_client) -> None:
    from mwrc.client_plugins import ClientPluginManager

    context.paths.plugin_dir.mkdir(parents=True)
    assert await ClientPluginManager(context).load("Nope") is False
    assert stub_client.frames == []


async def test_unload_enable_disable_shapes(context, stub_client) -> None:
    from mwrc.client_plugins import ClientPluginManager

    manager = ClientPluginManager(context)
    await manager.unload("UI")
    await manager.enable("UI")
    await manager.disable("UI")
    assert [frame["type"] for frame in stub_client.frames] == [
        "UnloadPlugin",
        "EnablePlugin",
        "DisablePlugin",
    ]


async def test_reload_unloads_then_loads(context, stub_client) -> None:
    from mwrc.client_plugins import ClientPluginManager

    root = context.paths.plugin_dir
    root.mkdir(parents=True)
    write_client_plugin(root, "UI")
    manager = ClientPluginManager(context)
    assert await manager.reload("UI") is True
    assert [frame["type"] for frame in stub_client.frames] == ["UnloadPlugin", "LoadPlugin"]


async def test_load_all_respects_manifest_type_and_enabled(context, stub_client) -> None:
    from mwrc.client_plugins import ClientPluginManager

    root = context.paths.plugin_dir
    root.mkdir(parents=True)
    write_client_plugin(root, "Good")
    (root / "ServerOnly").mkdir()
    (root / "ServerOnly" / "manifest.json").write_text(
        '{"name": "ServerOnly", "type": "server"}', encoding="utf-8"
    )
    off = write_client_plugin(root, "Off")
    (off / "manifest.json").write_text(
        '{"name": "Off", "type": "client", "enabled": false}', encoding="utf-8"
    )
    (root / "flat.lua").write_text("return {}\n", encoding="utf-8")
    loaded = await ClientPluginManager(context).load_all()
    assert sorted(loaded) == ["Good", "flat"]


async def test_folder_plugin_path_uses_the_configured_prefix(context, stub_client) -> None:
    from mwrc.client_plugins import ClientPluginManager

    root = context.paths.plugin_dir
    root.mkdir(parents=True)
    write_client_plugin(root, "UI")
    context.client_path_prefix = "Z:/"
    await ClientPluginManager(context).load("UI")
    assert stub_client.frames[0]["data"]["plugin_path"].startswith("Z:/")


async def test_client_plugin_state_resets_on_disconnect(context) -> None:
    from mwrc.client_plugins import ClientPluginManager

    root = context.paths.plugin_dir
    root.mkdir(parents=True)
    write_client_plugin(root, "UI")

    class Stub:
        async def send(self, frame: str) -> None:
            return None

    context.active_client = Stub()
    manager = ClientPluginManager(context)
    context.client_plugins = manager
    await manager.load("UI")
    manager.reset()
    assert manager.loaded_names == set()


async def test_list_remote_sends_the_documented_type(context, stub_client) -> None:
    from mwrc.client_plugins import ClientPluginManager

    await ClientPluginManager(context).list_remote()
    assert stub_client.frames[0]["type"] == "ListPlugins"
