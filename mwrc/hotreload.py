from __future__ import annotations

import asyncio
import subprocess
import sys
import threading
import time
from collections.abc import AsyncIterator, Iterable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from loguru import logger
from watchfiles import Change, awatch

from mwrc.manifest import MANIFEST_NAME
from mwrc.paths import within_root

if TYPE_CHECKING:
    from mwrc.context import AppContext
    from mwrc.manifest import PluginManifest

SIGNIFICANT_FILES = {"manifest.json", "server.py", "plugin.py", "client.lua"}
DEBOUNCE_MS = 500

LUA_SRC_PARTS = ("src", "lua")
BUILD_SCRIPT = Path("tools") / "build_client.py"
BUILD_TIMEOUT_SECONDS = 60

KIND_FOLDER = "folder"
KIND_FLAT = "flat"
KIND_LUA_SRC = "lua_src"
FLAT_EXTS = {".py", ".lua"}

_debounce: dict[str, int] = {}
_suppress_count = 0
_self_written_client: dict[str, bytes] = {}
_self_written_lock = threading.Lock()


def _now_ms() -> int:
    return int(time.monotonic() * 1000)


def reset_watch_state() -> None:
    _debounce.clear()
    with _self_written_lock:
        _self_written_client.clear()


def _debounce_ms() -> int:
    try:
        from mwrc.context import get_context

        value = get_context().config.hotreload_debounce_ms
    except (RuntimeError, AttributeError, TypeError, ValueError):
        return DEBOUNCE_MS
    return max(0, int(value))


def quiet_for_ms(name: str) -> int:
    """Milliseconds since this plugin was last handled by the watcher."""
    last = _debounce.get(name)
    if last is None:
        return _debounce_ms()
    return _now_ms() - last


def _plugin_dir() -> Path:
    from mwrc.context import get_context

    return get_context().paths.plugin_dir


def _is_disabled_path(path: str | Path) -> bool:
    return any(part.endswith(".disabled") for part in Path(path).parts)


def _load_manifest(folder: Path) -> PluginManifest | None:
    from mwrc.manifest import ManifestError, load_manifest

    try:
        return load_manifest(folder)
    except (ManifestError, OSError):
        return None


def _manifest_of(folder: Path) -> tuple[str, str] | None:
    """(manifest name, entry file) for a plugin folder, or None when unreadable."""
    manifest = _load_manifest(folder)
    if manifest is None:
        return None
    return manifest.name, manifest.entry_file


def _loaded_folder_names() -> set[str]:
    """Directory names of plugins the server manager currently holds."""
    return set(_loaded_by_folder())


def _loaded_by_folder() -> dict[str, str]:
    """Loaded plugin name keyed by its directory name."""
    from mwrc.context import get_context

    manager = get_context().plugins
    if manager is None:
        return {}
    pairs: dict[str, str] = {}
    for name, plugin in manager.loaded.items():
        folder = getattr(plugin, "folder", None)
        if folder is not None:
            pairs[folder.name] = name
    return pairs


def _identify_plugin(event_path: str | Path) -> tuple[str | None, str | None]:
    plugin_dir = _plugin_dir()
    located = within_root(event_path, plugin_dir)
    if located is None:
        return None, None
    _, parts = located
    if not parts or parts[0].endswith(".disabled") or parts[0].startswith("."):
        return None, None
    if Path(event_path).is_dir():
        return None, None
    if len(parts) == 1:
        # The suffix is the only evidence left once a flat plugin has been deleted.
        entry_name = Path(parts[0])
        if entry_name.suffix in FLAT_EXTS:
            return entry_name.stem, KIND_FLAT
        # A deleted folder arrives as the folder itself; match it against what is loaded.
        if entry_name.name in _loaded_folder_names():
            return _loaded_by_folder()[entry_name.name], KIND_FOLDER
        return None, None
    folder = parts[0]
    folder_path = plugin_dir / folder
    if not folder_path.is_dir() or _is_disabled_path(folder_path):
        return None, None
    identity = _manifest_of(folder_path)
    if identity is None:
        # No manifest: a loaded plugin keeps its manifest identity, otherwise
        # fall back to the directory name for the known entry names.
        loaded = _loaded_by_folder()
        if folder in loaded:
            name = loaded[folder]
            try:
                plugin = _server_manager().loaded.get(name)
                entry_file = plugin.manifest.entry_file if plugin and plugin.manifest else None
            except RuntimeError:
                entry_file = None
        else:
            name = folder
            entry_file = None
    else:
        name, entry_file = identity
    filename = parts[-1]
    if (
        len(parts) >= 4
        and parts[1] == LUA_SRC_PARTS[0]
        and parts[2] == LUA_SRC_PARTS[1]
        and filename.endswith(".lua")
    ):
        if (folder_path / BUILD_SCRIPT).is_file():
            return name, KIND_LUA_SRC
        return None, None
    if filename == MANIFEST_NAME or filename == "client.lua":
        return name, KIND_FOLDER
    if entry_file is not None and filename == entry_file:
        return name, KIND_FOLDER
    # Any other Python file in the folder is part of the plugin: the entry may
    # import a sibling module or a package, and reloading only on the entry would
    # keep serving the old code from sys.modules.
    if filename.endswith(".py"):
        return name, KIND_FOLDER
    if entry_file is None and filename in SIGNIFICANT_FILES:
        return name, KIND_FOLDER
    return None, None


def _is_self_written_client(event_path: str) -> bool:
    if not event_path:
        return False
    resolved = str(Path(event_path).resolve())
    with _self_written_lock:
        expected = _self_written_client.get(resolved)
    if expected is None:
        return False
    try:
        return Path(resolved).read_bytes() == expected
    except OSError:
        return False


def _build_client_bundle(name: str, folder_path: str) -> bool:
    script = (Path(folder_path) / BUILD_SCRIPT).resolve()
    client_path = Path(folder_path) / "client.lua"
    if not script.is_file():
        logger.error(
            f"[HotReload] Build script not found for {name}: {script}; keeping existing client.lua"
        )
        return False
    try:
        result = subprocess.run(
            [sys.executable, str(script)],
            cwd=folder_path,
            capture_output=True,
            text=True,
            timeout=BUILD_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        logger.error(
            f"[HotReload] Build for {name} timed out after {BUILD_TIMEOUT_SECONDS}s; "
            "keeping existing client.lua"
        )
        return False
    except OSError as exc:
        logger.error(f"[HotReload] Could not run build for {name}: {exc}; keeping client.lua")
        return False
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        logger.error(
            f"[HotReload] Build failed for {name} (exit {result.returncode}); "
            f"keeping existing client.lua: {detail}"
        )
        return False
    try:
        after = client_path.read_bytes()
    except OSError as exc:
        logger.error(f"[HotReload] Build for {name} produced no readable client.lua: {exc}")
        return False
    if after is not None:
        with _self_written_lock:
            _self_written_client[str(client_path.resolve())] = after
    if result.stdout.strip():
        logger.debug(f"[HotReload] Build for {name}: {result.stdout.strip()}")
    return True


def _target_enabled(name: str, folder: Path) -> bool:
    """Whether the loader would have this plugin enabled right now.

    The ``pluginstate.json`` override wins over the manifest flag, so a manual
    ``/pm enable`` of a plugin whose manifest still says disabled must not be
    undone by the watcher. Asking the manager keeps the watcher on the same rule
    the loader uses instead of reading the manifest alone.
    """
    manager = _server_manager()
    return bool(manager.is_enabled(name, _load_manifest(folder)))


def _only_enabled_differs(loaded: PluginManifest | None, on_disk: PluginManifest | None) -> bool:
    """True when the on-disk manifest is the loaded one except for ``enabled``."""
    if loaded is None or on_disk is None:
        return False
    return loaded.model_copy(update={"enabled": on_disk.enabled}) == on_disk


def _server_manager() -> Any:
    from mwrc.context import get_context

    manager = get_context().plugins
    if manager is None:
        raise RuntimeError("plugin manager is not attached to the context")
    return manager


def _client_manager() -> Any:
    from mwrc.context import get_context

    return get_context().client_plugins


def _do_server_reload(name: str) -> None:
    manager = _server_manager()
    if name in manager.loaded:
        logger.info(f"[HotReload] Reloading server plugin: {name}")
        manager.reload(name)
    else:
        logger.info(f"[HotReload] Loading new server plugin: {name}")
        manager.load(name)


def _enable_loaded(name: str) -> None:
    manager = _server_manager()
    plugin = manager.loaded.get(name)
    if plugin is not None and not plugin.enabled:
        logger.info(f"[HotReload] Enabling server plugin: {name}")
        manager.enable(name)


def _do_server_unload(name: str) -> None:
    manager = _server_manager()
    if name in manager.loaded:
        logger.info(f"[HotReload] Unloading server plugin: {name}")
        manager.unload(name)


def _invalidate_client_index(manager: Any) -> None:
    invalidate = getattr(manager, "invalidate", None)
    if callable(invalidate):
        invalidate()


async def _reload_client(name: str, folder: Path | None) -> None:
    manager = _client_manager()
    if manager is None:
        return
    _invalidate_client_index(manager)
    await manager.reload(name, folder_path=folder)


async def _unload_client(name: str) -> None:
    manager = _client_manager()
    if manager is None:
        return
    _invalidate_client_index(manager)
    await manager.unload(name)


def suppress_reload() -> None:
    global _suppress_count
    _suppress_count += 1


def unsuppress_reload() -> None:
    global _suppress_count
    _suppress_count = max(0, _suppress_count - 1)


@contextmanager
def suppression() -> Iterator[None]:
    suppress_reload()
    try:
        yield
    finally:
        unsuppress_reload()


def _folder_for(path: str | Path) -> Path:
    """The plugin folder the event path sits in (the plugin dir for a flat file)."""
    plugin_dir = _plugin_dir()
    located = within_root(path, plugin_dir)
    parts = located[1] if located is not None else ()
    if not parts:
        return plugin_dir
    if len(parts) == 1:
        candidate = plugin_dir / parts[0]
        if candidate.is_dir() or parts[0] in _loaded_folder_names():
            return candidate
        if candidate.suffix in FLAT_EXTS:
            return plugin_dir
        return candidate
    return plugin_dir / parts[0]


def _mark_handled(name: str) -> None:
    _debounce[name] = _now_ms()


@dataclass
class _Group:
    name: str
    folder: Path
    kinds: set[str] = field(default_factory=set)
    paths: list[Path] = field(default_factory=list)


async def _handle_change(change: Change, path: str) -> None:
    await _handle_batch({(change, path)})


async def _handle_batch(batch: Iterable[tuple[Change, str]]) -> None:
    groups: dict[tuple[str, Path], _Group] = {}
    for _change, path in batch:
        if _suppress_count > 0 or _is_disabled_path(path):
            continue
        if _is_self_written_client(path):
            continue
        candidate = Path(path)
        name, kind = _identify_plugin(path)
        if not name or kind is None:
            continue
        folder = _folder_for(path)
        group = groups.get((name, folder))
        if group is None:
            group = _Group(name=name, folder=folder)
            groups[(name, folder)] = group
        group.kinds.add(kind)
        group.paths.append(candidate)
    for group in groups.values():
        try:
            await _reconcile_entry(group)
        except Exception:
            logger.exception(f"[HotReload] failed to handle {group.name} ({group.folder})")


async def _reconcile_entry(group: _Group) -> None:
    name = group.name
    folder = group.folder
    kinds = group.kinds
    paths = group.paths
    plugin_dir = _plugin_dir()
    manager = _server_manager()

    lua_only = KIND_LUA_SRC in kinds and not any(
        p.name == MANIFEST_NAME or p.name == "client.lua" or p.suffix == ".py" for p in paths
    )
    if lua_only:
        if not _target_enabled(name, folder):
            logger.info(f"[HotReload] Plugin {name} is disabled; skipping Lua rebuild")
            _mark_handled(name)
            return
        with suppression():
            built = await asyncio.to_thread(_build_client_bundle, name, str(folder))
            if not built:
                _mark_handled(name)
                return
            await _reload_client(name, folder)
        _mark_handled(name)
        return

    is_flat = KIND_FLAT in kinds or (
        folder == plugin_dir
        and any(p.parent == plugin_dir and p.suffix in FLAT_EXTS for p in paths)
    )
    if is_flat:
        py_path = plugin_dir / f"{name}.py"
        lua_path = plugin_dir / f"{name}.lua"
        if not py_path.is_file() and not lua_path.is_file():
            _do_server_unload(name)
            await _unload_client(name)
            _mark_handled(name)
            return
        is_enabled = getattr(manager, "is_enabled", None)
        if callable(is_enabled) and not is_enabled(name):
            _do_server_unload(name)
            await _unload_client(name)
            _mark_handled(name)
            return
        if py_path.is_file():
            _do_server_reload(name)
        else:
            await _reload_client(name, None)
        _mark_handled(name)
        return

    if not folder.is_dir():
        _do_server_unload(name)
        await _unload_client(name)
        _mark_handled(name)
        return

    manifest_touched = any(p.name == MANIFEST_NAME or p == folder for p in paths)
    on_disk = _load_manifest(folder)
    plugin = manager.loaded.get(name)
    if (
        manifest_touched
        and plugin is not None
        and _only_enabled_differs(plugin.manifest, on_disk)
        and all(p.name == MANIFEST_NAME or p == folder for p in paths)
    ):
        # A plugin that mirrors its enabled flag into manifest.json echoes its own
        # state here; applying only the flag keeps the lifecycle from running again.
        plugin.manifest = on_disk
        if not manager.is_enabled(name, on_disk):
            _do_server_unload(name)
            await _unload_client(name)
        elif not plugin.enabled:
            _enable_loaded(name)
            if (
                on_disk is not None
                and on_disk.type in ("client", "both")
                and (folder / "client.lua").is_file()
            ):
                await _reload_client(name, folder)
        _mark_handled(name)
        return

    if on_disk is None:
        if (folder / MANIFEST_NAME).is_file():
            _do_server_reload(name)
            await _unload_client(name)
        else:
            _do_server_unload(name)
            await _unload_client(name)
        _mark_handled(name)
        return

    if not manager.is_enabled(name, on_disk):
        _do_server_unload(name)
        await _unload_client(name)
        _mark_handled(name)
        return

    server_changed = manifest_touched or any(p.suffix == ".py" for p in paths)
    client_changed = (
        manifest_touched or KIND_LUA_SRC in kinds or any(p.name == "client.lua" for p in paths)
    )
    if KIND_LUA_SRC in kinds:
        if not _target_enabled(name, folder):
            logger.info(f"[HotReload] Plugin {name} is disabled; skipping Lua rebuild")
            _mark_handled(name)
            return
        with suppression():
            built = await asyncio.to_thread(_build_client_bundle, name, str(folder))
        if not built:
            _mark_handled(name)
            return
        client_changed = True

    has_server = on_disk.has_server_half and (folder / on_disk.entry_file).is_file()
    if server_changed:
        if has_server:
            _do_server_reload(name)
        else:
            _do_server_unload(name)

    has_client = on_disk.type in ("client", "both") and (folder / "client.lua").is_file()
    if has_client:
        if client_changed:
            await _reload_client(name, folder)
    elif client_changed:
        await _unload_client(name)
    _mark_handled(name)


class HotReload:
    def __init__(self, context: AppContext) -> None:
        self._context = context
        self._task: Any = None
        self._stop_event: asyncio.Event | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def suppress(self) -> Any:
        return suppression()

    def quiet_for_ms(self, name: str) -> int:
        """How long this plugin has been free of an accepted change event."""
        return quiet_for_ms(name)

    async def start(self) -> None:
        if not (self._context.hotreload_enabled and self._context.config.hotreload_enabled):
            logger.info("hot reload disabled (--no-hotreload or hotreload_enabled=false)")
            return
        if self.running:
            logger.warning("hot reload is already running")
            return
        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(self._run(), name="mwrc-hotreload")
        logger.info(f"hot reload watching {self._context.paths.plugin_dir}")

    async def stop(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
        task = self._task
        self._task = None
        self._stop_event = None
        if task is None:
            return
        task.cancel()
        with suppress(BaseException):
            await task
        logger.info("hot reload stopped")

    async def _run(self) -> None:
        async for batch in self._watch():
            await _handle_batch(batch)

    async def _watch(self) -> AsyncIterator[set[tuple[Change, str]]]:
        async for batch in awatch(
            self._context.paths.plugin_dir,
            stop_event=self._stop_event,
            debounce=_debounce_ms(),
            recursive=True,
        ):
            yield batch
