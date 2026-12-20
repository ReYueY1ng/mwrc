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


def write_client_plugin(
    root: Path, name: str, *, folder: str | None = None, body: str = "return {}\n"
) -> Path:
    plugin_folder = root / (folder if folder is not None else name)
    plugin_folder.mkdir(parents=True)
    (plugin_folder / "client.lua").write_text(body, encoding="utf-8")
    (plugin_folder / "manifest.json").write_text(
        f'{{"name": "{name}", "type": "client", "enabled": true}}', encoding="utf-8"
    )
    return plugin_folder


def test_find_resolves_a_folder_by_its_manifest_name(context) -> None:
    """/cpm prints manifest names, so it must be able to act on one."""
    from mwrc.client_plugins import ClientPluginManager

    root = context.paths.plugin_dir
    root.mkdir(parents=True)
    folder = write_client_plugin(root, "NoFPSLimit", folder="nofpslimit")
    assert ClientPluginManager(context)._find("NoFPSLimit") == (
        folder,
        folder / "client.lua",
    )


def test_find_still_resolves_a_folder_by_its_directory_name(context) -> None:
    from mwrc.client_plugins import ClientPluginManager

    root = context.paths.plugin_dir
    root.mkdir(parents=True)
    folder = write_client_plugin(root, "NoFPSLimit", folder="nofpslimit")
    assert ClientPluginManager(context)._find("nofpslimit") == (
        folder,
        folder / "client.lua",
    )


def test_find_of_an_unknown_name_returns_none_without_raising(context) -> None:
    from mwrc.client_plugins import ClientPluginManager

    root = context.paths.plugin_dir
    root.mkdir(parents=True)
    write_client_plugin(root, "Known", folder="known")
    broken = root / "Broken"
    broken.mkdir()
    (broken / "manifest.json").write_text("{not json", encoding="utf-8")
    assert ClientPluginManager(context)._find("Missing") == (None, None)


def test_find_warns_and_picks_one_folder_for_a_duplicate_manifest_name(context) -> None:
    from loguru import logger

    from mwrc.client_plugins import ClientPluginManager

    root = context.paths.plugin_dir
    root.mkdir(parents=True)
    write_client_plugin(root, "Twice", folder="b-second")
    write_client_plugin(root, "Twice", folder="a-first")
    warnings: list[str] = []
    handler = logger.add(lambda m: warnings.append(str(m)), level="WARNING")
    try:
        found = ClientPluginManager(context)._find("Twice")
    finally:
        logger.remove(handler)
    assert found == (root / "a-first", root / "a-first" / "client.lua")
    assert any("more than one folder" in line for line in warnings)
    assert any("a-first" in line and "b-second" in line for line in warnings)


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


async def test_a_name_with_path_separators_is_refused(context, stub_client) -> None:
    from mwrc.client_plugins import ClientPluginManager

    root = context.paths.plugin_dir
    root.mkdir(parents=True)
    (root.parent / "outside.lua").write_text("return {}\n", encoding="utf-8")
    manager = ClientPluginManager(context)
    assert manager._find("../outside") == (None, None)
    assert await manager.load("../outside") is False
    assert stub_client.frames == []


async def test_a_folder_path_outside_the_plugin_dir_is_refused(context, stub_client) -> None:
    from mwrc.client_plugins import ClientPluginManager

    outside = context.paths.root / "elsewhere"
    outside.mkdir(parents=True)
    (outside / "client.lua").write_text("return {}\n", encoding="utf-8")
    manager = ClientPluginManager(context)
    assert await manager.load("Escape", folder_path=outside) is False
    assert stub_client.frames == []


async def test_a_symlinked_plugin_folder_loads(context, stub_client) -> None:
    from mwrc.client_plugins import ClientPluginManager

    root = context.paths.plugin_dir
    root.mkdir(parents=True)
    checkout = context.paths.root / "checkouts" / "linked"
    checkout.mkdir(parents=True)
    (checkout / "client.lua").write_text("return 42\n", encoding="utf-8")
    (checkout / "manifest.json").write_text(
        '{"name": "Linked", "type": "client", "enabled": true}', encoding="utf-8"
    )
    (root / "linked").symlink_to(checkout, target_is_directory=True)

    manager = ClientPluginManager(context)
    assert await manager.load("linked") is True
    assert stub_client.frames[0]["data"]["scriptstr"] == "return 42\n"


async def test_a_client_lua_symlinked_outside_is_still_refused(context, stub_client) -> None:
    from mwrc.client_plugins import ClientPluginManager

    root = context.paths.plugin_dir
    root.mkdir(parents=True)
    outside = context.paths.root / "elsewhere.lua"
    outside.write_text("return {}\n", encoding="utf-8")
    folder = write_client_plugin(root, "Sneaky")
    (folder / "client.lua").unlink()
    (folder / "client.lua").symlink_to(outside)

    manager = ClientPluginManager(context)
    assert await manager.load("Sneaky") is False
    assert stub_client.frames == []


async def test_load_all_sends_one_batch_frame(context, stub_client) -> None:
    from mwrc.client_plugins import ClientPluginManager

    root = context.paths.plugin_dir
    root.mkdir(parents=True)
    write_client_plugin(root, "Alpha")
    write_client_plugin(root, "Beta")
    loaded = await ClientPluginManager(context).load_all()
    assert sorted(loaded) == ["Alpha", "Beta"]
    assert len(stub_client.frames) == 1, "one frame carries every LoadPlugin"
    assert isinstance(stub_client.frames[0], list)
    assert sorted(frame["data"]["name"] for frame in stub_client.frames[0]) == ["Alpha", "Beta"]
    assert all(frame["type"] == "LoadPlugin" for frame in stub_client.frames[0])


async def test_load_all_with_a_large_script_sends_a_payload_hint_first(
    context, stub_client
) -> None:
    from mwrc.client_plugins import ClientPluginManager

    root = context.paths.plugin_dir
    root.mkdir(parents=True)
    write_client_plugin(root, "Big", body="return '" + "x" * 9000 + "'\n")
    assert await ClientPluginManager(context).load_all() == ["Big"]
    assert len(stub_client.frames) == 2, "hint and payload are two frames"
    hint = stub_client.frames[0]
    assert hint["type"] == "payload_hint"
    assert hint["data"]["bytes"] > 8192
    assert isinstance(stub_client.frames[1], list)


def test_the_manifest_index_is_rebuilt_after_invalidate(context) -> None:
    from mwrc.client_plugins import ClientPluginManager

    root = context.paths.plugin_dir
    root.mkdir(parents=True)
    write_client_plugin(root, "Renamed", folder="first-name")
    manager = ClientPluginManager(context)
    assert manager._find("Renamed")[0] is not None
    folder = root / "first-name"
    (folder / "manifest.json").write_text(
        '{"name": "Other", "type": "client", "enabled": true}', encoding="utf-8"
    )
    assert manager._find("Renamed")[0] is not None, "a cached index still answers"
    manager.invalidate()
    assert manager._find("Renamed")[0] is None
    assert manager._find("Other")[0] == folder
