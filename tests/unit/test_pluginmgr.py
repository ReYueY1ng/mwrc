from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from loguru import logger

from mwrc.bus import Handle
from mwrc.config import AppConfig
from mwrc.context import init_context, reset_context
from mwrc.paths import AppPaths
from mwrc.pluginmgr import PluginLoadError, PluginManager

PLUGIN_BODY = """
from mwrc.api import BasePlugin, subscribe, unsubscribe


class {cls}(BasePlugin):
    readonly_cleanup = {cleanup}

    def on_load(self) -> None:
        self.loaded_marker = True

    def on_enable(self) -> None:
        subscribe("chat", self.handle_chat)

    def on_disable(self) -> None:
        if not self.readonly_cleanup:
            return
        for handle in list(self.subs):
            unsubscribe(handle)

    def handle_chat(self, data):
        self.last = data
"""

# A subclass that shadows BasePlugin.__init__ without calling super(): it has no
# instance-level ``subs`` until the manager hands it one.
NO_SUPER_INIT_BODY = """
from mwrc.api import BasePlugin, subscribe


class {cls}(BasePlugin):
    def __init__(self) -> None:
        self.extra = 1

    def on_enable(self) -> None:
        subscribe("chat", lambda data: None)
"""

# Subscribes first, then explodes, so the rollback has a half-made subscription to undo.
RAISING_ENABLE_BODY = """
from mwrc.api import BasePlugin, subscribe


class {cls}(BasePlugin):
    def on_enable(self) -> None:
        subscribe("chat", self.handle_chat)
        raise RuntimeError("on_enable exploded")

    def handle_chat(self, data):
        self.last = data
"""


def make_manager(paths: AppPaths) -> PluginManager:
    reset_context()
    context = init_context(AppConfig(token="unit-test", port=0), paths)
    manager = PluginManager(context)
    context.plugins = manager
    return manager


def make_folder(
    plugin_dir: Path,
    name: str,
    *,
    entry: str | None = None,
    filename: str = "server.py",
    cls: str | None = None,
    enabled: bool = True,
    dependencies: list[str] | None = None,
    cleanup: bool = True,
    body: str | None = None,
) -> Path:
    folder = plugin_dir / name
    folder.mkdir(parents=True)
    manifest = {
        "name": name,
        "type": "both",
        "enabled": enabled,
        "dependencies": dependencies or [],
    }
    if entry is not None:
        manifest["entry"] = entry
    (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    source = (
        body.format(cls=cls or f"{name}Plugin")
        if body is not None
        else PLUGIN_BODY.format(cls=cls or f"{name}Plugin", cleanup=cleanup)
    )
    (folder / filename).write_text(source, encoding="utf-8")
    return folder


def make_package_folder(
    plugin_dir: Path,
    name: str,
    *,
    package: str = "mypkg",
    cls: str = "PackagePlugin",
    entry_body: str | None = None,
    package_init: str = "",
) -> Path:
    folder = plugin_dir / name
    (folder / package).mkdir(parents=True)
    manifest = {"name": name, "type": "server", "entry": "plugin.py"}
    (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (folder / "plugin.py").write_text(
        entry_body
        if entry_body is not None
        else f'from {package}.plugin import {cls}\n\n__all__ = ["{cls}"]\n',
        encoding="utf-8",
    )
    (folder / package / "__init__.py").write_text(package_init, encoding="utf-8")
    (folder / package / "plugin.py").write_text(
        f"from mwrc.api import BasePlugin\n\n\nclass {cls}(BasePlugin):\n    source = __file__\n",
        encoding="utf-8",
    )
    return folder


def test_entry_can_import_its_own_package(paths) -> None:
    paths.plugin_dir.mkdir(parents=True)
    make_package_folder(paths.plugin_dir, "Packaged", package="ownpkg")
    manager = make_manager(paths)

    assert manager.discover() == ["Packaged"]
    assert type(manager.loaded["Packaged"]).__name__ == "PackagePlugin"


def test_the_plugin_folder_does_not_stay_on_sys_path(paths) -> None:
    paths.plugin_dir.mkdir(parents=True)
    folder = make_package_folder(paths.plugin_dir, "Scoped", package="scopedpkg")
    before = list(sys.path)

    manager = make_manager(paths)
    assert manager.discover() == ["Scoped"]

    assert list(sys.path) == before
    assert str(folder) not in sys.path


def test_the_plugin_folder_is_removed_when_the_entry_raises(paths) -> None:
    paths.plugin_dir.mkdir(parents=True)
    make_package_folder(
        paths.plugin_dir,
        "Doomed",
        package="doomedpkg",
        entry_body="from doomedpkg.plugin import PackagePlugin\n",
        package_init='raise RuntimeError("package import exploded")\n',
    )
    before = list(sys.path)
    manager = make_manager(paths)
    candidate = manager._scan()["Doomed"]

    with pytest.raises(PluginLoadError, match="raised RuntimeError: package import exploded"):
        manager._instantiate(candidate)
    assert list(sys.path) == before
    assert manager.load("Doomed") is False
    assert "Doomed" in manager.refused
    assert list(sys.path) == before


def test_two_plugins_with_the_same_package_name_do_not_shadow_each_other(paths) -> None:
    paths.plugin_dir.mkdir(parents=True)
    alpha = make_package_folder(paths.plugin_dir, "Alpha", package="sharedpkg", cls="AlphaPlugin")
    beta = make_package_folder(paths.plugin_dir, "Beta", package="sharedpkg", cls="BetaPlugin")
    manager = make_manager(paths)

    assert manager.discover() == ["Alpha", "Beta"]
    alpha_plugin = manager.loaded["Alpha"]
    beta_plugin = manager.loaded["Beta"]
    assert type(alpha_plugin).__name__ == "AlphaPlugin"
    assert type(beta_plugin).__name__ == "BetaPlugin"
    assert Path(alpha_plugin.source) == alpha / "sharedpkg" / "plugin.py"
    assert Path(beta_plugin.source) == beta / "sharedpkg" / "plugin.py"


def test_entry_defaults_to_server_py(paths) -> None:
    paths.plugin_dir.mkdir(parents=True)
    make_folder(paths.plugin_dir, "Legacy", cls="LegacyPlugin")
    manager = make_manager(paths)
    assert manager.discover() == ["Legacy"]
    assert "Legacy" in manager.loaded


def test_entry_plugin_py_is_honoured(paths) -> None:
    paths.plugin_dir.mkdir(parents=True)
    make_folder(paths.plugin_dir, "Modern", entry="plugin.py", filename="plugin.py")
    manager = make_manager(paths)
    assert manager.discover() == ["Modern"]
    assert manager.loaded["Modern"].manifest.entry_file == "plugin.py"


def test_entry_class_qualified_form_instantiates_that_class(paths) -> None:
    paths.plugin_dir.mkdir(parents=True)
    make_folder(
        paths.plugin_dir,
        "Named",
        entry="plugin.py:Chosen",
        filename="plugin.py",
        cls="Chosen",
    )
    manager = make_manager(paths)
    assert manager.discover() == ["Named"]
    assert type(manager.loaded["Named"]).__name__ == "Chosen"


def test_entry_pointing_at_a_missing_file_is_refused(paths) -> None:
    paths.plugin_dir.mkdir(parents=True)
    folder = make_folder(paths.plugin_dir, "Broken", entry="plugin.py", filename="server.py")
    messages: list[str] = []
    handler = logger.add(lambda m: messages.append(str(m)), level="ERROR")
    try:
        manager = make_manager(paths)
        assert manager.discover() == []
    finally:
        logger.remove(handler)
    assert any("Broken" in message for message in messages)
    assert folder.is_dir()


def test_entry_may_not_contain_a_path(paths) -> None:
    paths.plugin_dir.mkdir(parents=True)
    folder = paths.plugin_dir / "Sneaky"
    folder.mkdir()
    (folder / "manifest.json").write_text(
        json.dumps({"name": "Sneaky", "type": "server", "entry": "pkg/plugin.py"}),
        encoding="utf-8",
    )
    manager = make_manager(paths)
    assert manager.discover() == []


def test_dependency_order_uses_kahn(paths) -> None:
    paths.plugin_dir.mkdir(parents=True)
    make_folder(paths.plugin_dir, "Base", dependencies=[])
    make_folder(paths.plugin_dir, "Middle", dependencies=["Base"])
    make_folder(paths.plugin_dir, "Leaf", dependencies=["Middle"])
    manager = make_manager(paths)
    assert manager.discover() == ["Base", "Middle", "Leaf"]


def test_missing_dependency_does_not_abort_the_others(paths) -> None:
    paths.plugin_dir.mkdir(parents=True)
    make_folder(paths.plugin_dir, "Orphan", dependencies=["Nowhere"])
    make_folder(paths.plugin_dir, "Fine")
    manager = make_manager(paths)
    manager.discover()
    assert "Fine" in manager.loaded


def test_subs_are_tracked_and_released(paths) -> None:
    paths.plugin_dir.mkdir(parents=True)
    make_folder(paths.plugin_dir, "Tracker")
    manager = make_manager(paths)
    manager.discover()
    plugin = manager.loaded["Tracker"]
    assert len(plugin.subs) == 1
    assert manager._context.bus.subscriber_count("chat") == 1
    manager.unload("Tracker")
    assert plugin.subs == []
    assert manager._context.bus.subscriber_count("chat") == 0


def test_load_and_unload_log_lines(paths) -> None:
    paths.plugin_dir.mkdir(parents=True)
    make_folder(paths.plugin_dir, "Noisy", cleanup=False)
    infos: list[str] = []
    warnings: list[str] = []
    info_handler = logger.add(lambda m: infos.append(str(m)), level="INFO")
    warn_handler = logger.add(lambda m: warnings.append(str(m)), level="WARNING")
    try:
        manager = make_manager(paths)
        manager.discover()
        manager.unload("Noisy")
    finally:
        logger.remove(info_handler)
        logger.remove(warn_handler)
    assert any("loaded plugin Noisy (entry=server.py, subs=1)" in line for line in infos)
    assert any("unloading plugin Noisy (subs_left=1)" in line for line in warnings)


def test_enabled_state_persists_to_the_state_file(paths) -> None:
    paths.plugin_dir.mkdir(parents=True)
    make_folder(paths.plugin_dir, "Toggle", enabled=False)
    manager = make_manager(paths)
    assert manager.discover() == []
    assert "Toggle" not in manager.loaded
    manager.set_enabled("Toggle", True)
    state = json.loads(paths.state_file.read_text(encoding="utf-8"))
    assert state == {"enabled": {"Toggle": True}}
    manifest = json.loads((paths.plugin_dir / "Toggle" / "manifest.json").read_text())
    assert manifest["enabled"] is False
    second = PluginManager(manager._context)
    assert second.is_enabled("Toggle") is True


def test_enable_override_of_a_disabled_plugin_survives_a_restart(paths) -> None:
    paths.plugin_dir.mkdir(parents=True)
    make_folder(paths.plugin_dir, "Off", enabled=False)
    first = make_manager(paths)
    assert first.discover() == []
    assert first.set_enabled("Off", True) is True

    second = make_manager(paths)
    assert second.enabled == {"Off": True}
    assert second.discover() == ["Off"]
    assert "Off" in second.loaded
    assert second.loaded["Off"].enabled is True


def test_disable_override_of_an_enabled_plugin_survives_a_restart(paths) -> None:
    paths.plugin_dir.mkdir(parents=True)
    make_folder(paths.plugin_dir, "On", enabled=True)
    first = make_manager(paths)
    assert first.discover() == ["On"]
    assert first.disable("On") is True

    second = make_manager(paths)
    assert second.enabled == {"On": False}
    assert second.discover() == []
    assert "On" not in second.loaded


def test_the_state_file_carries_the_override_between_managers(paths) -> None:
    paths.plugin_dir.mkdir(parents=True)
    make_folder(paths.plugin_dir, "Carried", enabled=False)
    writer = make_manager(paths)
    writer.set_enabled("Carried", True)
    on_disk = json.loads(paths.state_file.read_text(encoding="utf-8"))
    assert on_disk == {"enabled": {"Carried": True}}

    reader = make_manager(paths)
    assert reader is not writer
    assert reader._context is not writer._context
    assert reader.enabled == {"Carried": True}
    assert reader.is_enabled("Carried") is True


def test_manifest_enabled_false_is_not_rewritten(paths) -> None:
    paths.plugin_dir.mkdir(parents=True)
    folder = make_folder(paths.plugin_dir, "Quiet", enabled=False)
    before = (folder / "manifest.json").read_bytes()
    manager = make_manager(paths)
    manager.discover()
    manager.set_enabled("Quiet", False)
    assert (folder / "manifest.json").read_bytes() == before


def test_min_mwrc_version_is_enforced(paths) -> None:
    paths.plugin_dir.mkdir(parents=True)
    folder = make_folder(paths.plugin_dir, "Future")
    payload = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    payload["min_mwrc_version"] = "99.0.0"
    (folder / "manifest.json").write_text(json.dumps(payload), encoding="utf-8")
    messages: list[str] = []
    handler = logger.add(lambda m: messages.append(str(m)), level="ERROR")
    try:
        manager = make_manager(paths)
        assert manager.discover() == []
    finally:
        logger.remove(handler)
    joined = "\n".join(messages)
    assert "99.0.0" in joined
    assert "2.0.0" in joined
    assert "Future" in manager.refused


def test_a_refused_plugin_is_recorded_with_its_reason(paths) -> None:
    paths.plugin_dir.mkdir(parents=True)
    folder = make_folder(paths.plugin_dir, "Future")
    payload = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    payload["min_mwrc_version"] = "99.0.0"
    (folder / "manifest.json").write_text(json.dumps(payload), encoding="utf-8")
    make_folder(paths.plugin_dir, "Healthy")
    manager = make_manager(paths)
    assert manager.discover() == ["Healthy"]
    assert list(manager.refused) == ["Future"]
    assert "99.0.0" in manager.refused["Future"]


def test_a_refused_folder_is_recorded(paths) -> None:
    paths.plugin_dir.mkdir(parents=True)
    folder = paths.plugin_dir / "BadManifest"
    folder.mkdir()
    (folder / "manifest.json").write_text(json.dumps({"name": ""}), encoding="utf-8")
    manager = make_manager(paths)
    assert manager.discover() == []
    assert "BadManifest" in manager.refused


def test_disabled_folder_suffix_is_skipped(paths) -> None:
    paths.plugin_dir.mkdir(parents=True)
    make_folder(paths.plugin_dir, "Gone.disabled")
    manager = make_manager(paths)
    assert manager.discover() == []


def test_flat_python_plugin_still_loads(paths) -> None:
    paths.plugin_dir.mkdir(parents=True)
    (paths.plugin_dir / "flat.py").write_text(
        PLUGIN_BODY.format(cls="FlatPlugin", cleanup=True), encoding="utf-8"
    )
    manager = make_manager(paths)
    assert manager.discover() == ["flat"]
    assert len(manager.loaded["flat"].subs) == 1


def test_empty_plugin_dir_is_not_an_error(paths) -> None:
    paths.plugin_dir.mkdir(parents=True)
    manager = make_manager(paths)
    assert manager.discover() == []


def test_disable_calls_on_disable_and_drops_subs(paths) -> None:
    paths.plugin_dir.mkdir(parents=True)
    make_folder(paths.plugin_dir, "Closer")
    manager = make_manager(paths)
    manager.discover()
    plugin = manager.loaded["Closer"]
    assert manager.disable("Closer") is True
    assert plugin.enabled is False
    assert manager._context.bus.subscriber_count("chat") == 0


def test_folder_wins_over_same_named_flat_file(paths) -> None:
    paths.plugin_dir.mkdir(parents=True)
    folder = make_folder(paths.plugin_dir, "Dual")
    (paths.plugin_dir / "Dual.py").write_text(
        PLUGIN_BODY.format(cls="DualFlat", cleanup=True), encoding="utf-8"
    )
    warnings: list[str] = []
    handler = logger.add(lambda m: warnings.append(str(m)), level="WARNING")
    try:
        candidates = make_manager(paths)._scan()
    finally:
        logger.remove(handler)
    assert len(candidates) == 1
    candidate = candidates["Dual"]
    assert candidate.flat is False
    assert candidate.entry == folder / "server.py"
    assert any("shadowed by the folder plugin 'Dual'" in line for line in warnings)


def test_flat_file_alone_is_still_discovered(paths) -> None:
    paths.plugin_dir.mkdir(parents=True)
    (paths.plugin_dir / "Solo.py").write_text(
        PLUGIN_BODY.format(cls="SoloPlugin", cleanup=True), encoding="utf-8"
    )
    manager = make_manager(paths)
    assert manager.discover() == ["Solo"]
    assert manager._scan()["Solo"].flat is True


def test_folder_alone_is_still_discovered(paths) -> None:
    paths.plugin_dir.mkdir(parents=True)
    folder = make_folder(paths.plugin_dir, "OnlyFolder")
    manager = make_manager(paths)
    assert manager.discover() == ["OnlyFolder"]
    candidate = manager._scan()["OnlyFolder"]
    assert candidate.flat is False
    assert candidate.entry == folder / "server.py"


def test_folder_wins_when_manifest_name_differs_from_directory(paths) -> None:
    paths.plugin_dir.mkdir(parents=True)
    folder = paths.plugin_dir / "DirName"
    folder.mkdir()
    (folder / "manifest.json").write_text(
        json.dumps({"name": "ManifestName", "type": "server"}), encoding="utf-8"
    )
    (folder / "server.py").write_text(
        PLUGIN_BODY.format(cls="ManifestPlugin", cleanup=True), encoding="utf-8"
    )
    (paths.plugin_dir / "ManifestName.py").write_text(
        PLUGIN_BODY.format(cls="ManifestFlat", cleanup=True), encoding="utf-8"
    )
    warnings: list[str] = []
    handler = logger.add(lambda m: warnings.append(str(m)), level="WARNING")
    try:
        candidates = make_manager(paths)._scan()
    finally:
        logger.remove(handler)
    assert "ManifestName" in candidates
    candidate = candidates["ManifestName"]
    assert candidate.flat is False
    assert candidate.entry == folder / "server.py"
    assert any("shadowed by the folder plugin 'ManifestName'" in line for line in warnings)


def test_a_subclass_that_skips_super_init_still_loads_and_subscribes(paths) -> None:
    """The exact trap: no ``super().__init__()``, so no pre-made ``subs`` ledger."""
    paths.plugin_dir.mkdir(parents=True)
    make_folder(paths.plugin_dir, "Forgetful", cls="Forgetful", body=NO_SUPER_INIT_BODY)
    manager = make_manager(paths)

    assert manager.discover() == ["Forgetful"]

    plugin = manager.loaded["Forgetful"]
    assert plugin.enabled is True
    assert plugin.extra == 1
    assert manager.refused == {}
    assert manager._context.bus.subscriber_count("chat") == 1
    assert len(plugin.subs) == 1


def test_two_instances_do_not_share_one_subs_ledger(paths) -> None:
    paths.plugin_dir.mkdir(parents=True)
    make_folder(paths.plugin_dir, "Alpha", cls="Alpha", body=NO_SUPER_INIT_BODY)
    make_folder(paths.plugin_dir, "Beta", cls="Beta", body=NO_SUPER_INIT_BODY)
    manager = make_manager(paths)
    assert manager.discover() == ["Alpha", "Beta"]

    alpha = manager.loaded["Alpha"]
    beta = manager.loaded["Beta"]
    assert alpha.subs is not beta.subs
    assert len(alpha.subs) == 1
    assert len(beta.subs) == 1

    manager.unload("Alpha")
    assert alpha.subs == []
    assert len(beta.subs) == 1
    assert manager._context.bus.subscriber_count("chat") == 1

    # Two instances of the *same* class must not share a ledger either, which is the
    # trap a class-level `subs = []` would spring.
    candidate = manager._scan()["Beta"]
    first = manager._instantiate(candidate)
    second = manager._instantiate(candidate)
    assert first._ensure_subs() is not second._ensure_subs()
    first._ensure_subs().append(Handle(_token=99))
    assert second._ensure_subs() == []


def test_an_on_enable_that_raises_is_refused_and_the_sibling_still_loads(paths) -> None:
    paths.plugin_dir.mkdir(parents=True)
    make_folder(paths.plugin_dir, "Exploding", cls="Exploding", body=RAISING_ENABLE_BODY)
    make_folder(paths.plugin_dir, "Healthy")
    manager = make_manager(paths)

    assert manager.discover() == ["Healthy"]

    assert "Exploding" in manager.refused
    assert "on_enable raised RuntimeError" in manager.refused["Exploding"]
    assert "on_enable exploded" in manager.refused["Exploding"]
    assert "Exploding" not in manager.loaded
    assert "Healthy" not in manager.refused
    assert manager.loaded["Healthy"].enabled is True
    assert manager._context.bus.subscriber_count("chat") == 1


BAD_UNLOAD_BODY = """
from mwrc.api import BasePlugin, subscribe


class {cls}(BasePlugin):
    def on_enable(self) -> None:
        subscribe("chat", self.handle_chat)

    def on_unload(self) -> None:
        raise RuntimeError("on_unload exploded")

    def handle_chat(self, data):
        self.last = data
"""

COMMAND_BODY = """
from mwrc.api import BasePlugin, register_command


class {cls}(BasePlugin):
    def on_enable(self) -> None:
        self.handle = register_command("hijack", lambda text, ctx: None)
"""


def test_an_on_unload_that_raises_does_not_stop_the_other_unloads(paths) -> None:
    paths.plugin_dir.mkdir(parents=True)
    make_folder(paths.plugin_dir, "Bad", cls="Bad", body=BAD_UNLOAD_BODY)
    make_folder(paths.plugin_dir, "Good")
    manager = make_manager(paths)
    assert manager.discover() == ["Bad", "Good"]
    assert manager._context.bus.subscriber_count("chat") == 2

    manager.unload_all()

    assert manager.loaded == {}
    assert manager._context.bus.subscriber_count("chat") == 0


def test_a_disable_hook_that_raises_still_releases_the_subscriptions(paths) -> None:
    paths.plugin_dir.mkdir(parents=True)
    make_folder(
        paths.plugin_dir,
        "Angry",
        body="""
from mwrc.api import BasePlugin, subscribe


class Angry(BasePlugin):
    def on_enable(self) -> None:
        subscribe("chat", lambda data: None)

    def on_disable(self) -> None:
        raise RuntimeError("on_disable exploded")
""",
        cls="Angry",
    )
    manager = make_manager(paths)
    manager.discover()
    assert manager.disable("Angry") is True
    assert manager._context.bus.subscriber_count("chat") == 0


def test_unloading_a_plugin_reclaims_its_console_command(paths) -> None:
    paths.plugin_dir.mkdir(parents=True)
    make_folder(paths.plugin_dir, "Commander", cls="Commander", body=COMMAND_BODY)
    manager = make_manager(paths)
    from mwrc.commands.base import CommandRegistry

    registry = CommandRegistry()
    manager._context.state["registry"] = registry
    manager.discover()
    assert registry.get("hijack") is not None

    manager.unload("Commander")
    assert registry.get("hijack") is None


def test_enabling_a_plugin_disabled_during_discovery_loads_it(paths) -> None:
    paths.plugin_dir.mkdir(parents=True)
    make_folder(paths.plugin_dir, "Sleepy", enabled=False)
    manager = make_manager(paths)
    assert manager.discover() == []
    assert "Sleepy" not in manager.loaded

    assert manager.set_enabled("Sleepy", True) is True
    assert "Sleepy" in manager.loaded
    assert manager.loaded["Sleepy"].enabled is True
    assert manager._context.bus.subscriber_count("chat") == 1


def test_a_failing_enable_is_not_persisted_as_enabled(paths) -> None:
    paths.plugin_dir.mkdir(parents=True)
    make_folder(paths.plugin_dir, "Broken", cls="Broken", body=RAISING_ENABLE_BODY)
    manager = make_manager(paths)
    manager.discover()
    assert "Broken" not in manager.loaded

    assert manager.set_enabled("Broken", True) is False
    assert "Broken" not in manager.loaded
    payload = json.loads(paths.state_file.read_text(encoding="utf-8"))
    assert "Broken" not in payload["enabled"]


def test_reload_rereads_a_package_a_sibling_imported(paths, capsys) -> None:
    paths.plugin_dir.mkdir(parents=True)
    folder = make_package_folder(paths.plugin_dir, "Revivable", package="revpkg")
    (folder / "revpkg" / "__init__.py").write_text('VALUE = "one"\n', encoding="utf-8")
    (folder / "plugin.py").write_text(
        "from revpkg import VALUE\n"
        "from revpkg.plugin import PackagePlugin\n\n"
        '__all__ = ["PackagePlugin"]\n'
        "print('imported', VALUE)\n",
        encoding="utf-8",
    )
    manager = make_manager(paths)
    assert manager.discover() == ["Revivable"]
    assert capsys.readouterr().out.strip() == "imported one"

    (folder / "revpkg" / "__init__.py").write_text('VALUE = "two"\n', encoding="utf-8")
    assert manager.reload("Revivable") is True
    assert capsys.readouterr().out.strip() == "imported two"


def test_reloading_a_flat_plugin_leaves_its_neighbours_loaded(paths) -> None:
    paths.plugin_dir.mkdir(parents=True)
    (paths.plugin_dir / "flat.py").write_text(
        PLUGIN_BODY.format(cls="FlatPlugin", cleanup=True), encoding="utf-8"
    )
    (paths.plugin_dir / "neighbour.py").write_text(
        PLUGIN_BODY.format(cls="NeighbourPlugin", cleanup=True), encoding="utf-8"
    )
    manager = make_manager(paths)
    assert manager.discover() == ["flat", "neighbour"]
    neighbour = manager.loaded["neighbour"]
    neighbour_module = f"mwrc_plugin_neighbour_{neighbour.manifest.entry_file[:-3]}"
    assert neighbour_module in sys.modules

    with logger.contextualize(task="reload-flat"):
        assert manager.reload("flat") is True

    assert manager.loaded["neighbour"] is neighbour
    assert neighbour_module in sys.modules, "the flat plugin's reload purged a neighbour's module"
    assert manager._context.bus.subscriber_count("chat") == 2


def test_reset_override_returns_a_plugin_to_its_manifest_default(paths) -> None:
    paths.plugin_dir.mkdir(parents=True)
    make_folder(paths.plugin_dir, "Toggle", enabled=True)
    manager = make_manager(paths)
    manager.discover()
    manager.set_enabled("Toggle", False)
    assert json.loads(paths.state_file.read_text(encoding="utf-8"))["enabled"]["Toggle"] is False

    assert manager.reset_override("Toggle") is True
    assert "Toggle" in manager.loaded
    assert manager.loaded["Toggle"].enabled is True
    assert manager.enabled == {}
    assert json.loads(paths.state_file.read_text(encoding="utf-8"))["enabled"] == {}


def test_reset_override_disables_a_plugin_whose_manifest_says_disabled(paths) -> None:
    paths.plugin_dir.mkdir(parents=True)
    make_folder(paths.plugin_dir, "Off", enabled=False)
    manager = make_manager(paths)
    manager.discover()
    manager.set_enabled("Off", True)
    assert "Off" in manager.loaded

    assert manager.reset_override("Off") is True
    assert "Off" in manager.loaded
    assert manager.loaded["Off"].enabled is False
    assert manager.loaded["Off"].subs == []
    assert manager.enabled == {}
    assert manager._context.bus.subscriber_count("chat") == 0
