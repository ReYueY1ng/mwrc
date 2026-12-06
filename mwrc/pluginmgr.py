from __future__ import annotations

import contextlib
import importlib
import importlib.util
import json
import shutil
import sys
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from loguru import logger

from mwrc.bus import Handle
from mwrc.depresolver import CircularDependencyError, MissingDependencyError, resolve_load_order
from mwrc.manifest import (
    MANIFEST_NAME,
    ManifestError,
    PluginManifest,
    check_min_version,
    load_manifest,
)

if TYPE_CHECKING:
    from mwrc.context import AppContext

_owner: ContextVar[BasePlugin | None] = ContextVar("mwrc_current_plugin", default=None)


class BasePlugin:
    name: str = ""
    subs: list[Handle]
    manifest: PluginManifest | None = None
    folder: Path | None = None
    context: AppContext | None = None
    enabled: bool = False

    def __init__(self) -> None:
        self.subs = []

    def _ensure_subs(self) -> list[Handle]:
        """Return this instance's handle ledger, creating it when it is missing.

        ``subs`` is annotated but carries no class-level value, so a subclass whose
        ``__init__`` forgets ``super().__init__()`` starts without it. Every read of
        the ledger goes through here, so one such plugin cannot take the manager down.
        """
        subs = self.__dict__.get("subs")
        if subs is None:
            subs = []
            self.subs = subs
        return subs

    def on_load(self) -> None:
        pass

    def on_enable(self) -> None:
        pass

    def on_disable(self) -> None:
        pass

    def on_unload(self) -> None:
        pass


def current_context() -> AppContext:
    owner = _owner.get()
    if owner is not None and owner.context is not None:
        return owner.context
    from mwrc.context import get_context

    return get_context()


def subscribe(event: str, callback: Any) -> Handle:
    handle = current_context().bus.subscribe(event, callback)
    owner = _owner.get()
    if owner is None:
        logger.warning(f"subscribe('{event}') outside a plugin lifecycle; handle is untracked")
    else:
        owner._ensure_subs().append(handle)
    return handle


def unsubscribe(handle: Handle) -> None:
    current_context().bus.unsubscribe(handle)
    owner = _owner.get()
    if owner is not None:
        subs = owner._ensure_subs()
        if handle in subs:
            subs.remove(handle)


def _call_in_owner(plugin: BasePlugin, hook: str) -> None:
    token = _owner.set(plugin)
    try:
        getattr(plugin, hook)()
    finally:
        _owner.reset(token)


def _safe_call(plugin: BasePlugin, hook: str) -> bool:
    """Run one lifecycle hook without letting its exception stop shutdown.

    ``on_disable``/``on_unload`` run inside the CLI's ``finally`` block. One
    plugin raising there used to abort the loop, leaving every plugin after it
    loaded (with live subscriptions) and hiding the shutdown log line. Each
    hook is isolated so the rest of the teardown always runs.
    """
    try:
        _call_in_owner(plugin, hook)
    except Exception:
        logger.exception(f"plugin {plugin.name}.{hook} failed")
        return False
    return True


def _module_file(module: Any) -> Path | None:
    origin = getattr(module, "__file__", None)
    return Path(origin).resolve() if origin is not None else None


def _park_siblings(folder: Path, root: Path) -> dict[str, Any]:
    """Modules another plugin folder already put in ``sys.modules``.

    Caching is keyed by module name only, so the second plugin to ship a package of
    the same name would otherwise resolve its ``import`` against the first one's
    files. Parking them for the duration of this entry's load is what keeps each
    plugin on its own folder; ``_unpark`` puts the originals back afterwards.
    """
    mine = folder.resolve()
    parked: dict[str, Any] = {}
    for name, module in list(sys.modules.items()):
        origin = _module_file(module)
        if origin is not None and origin.is_relative_to(root) and not origin.is_relative_to(mine):
            parked[name] = module
            del sys.modules[name]
    return parked


def _unpark(parked: dict[str, Any], folder: Path, *, loaded: bool) -> None:
    """Put the parked siblings back, dropping what this load left under those names."""
    mine = folder.resolve()
    if not parked:
        return
    tops = {name.partition(".")[0] for name in parked}
    for name in [n for n in sys.modules if n.partition(".")[0] in tops]:
        origin = _module_file(sys.modules[name])
        if not loaded or origin is None or not origin.is_relative_to(mine):
            del sys.modules[name]
    sys.modules.update(parked)


@dataclass(frozen=True)
class _Candidate:
    name: str
    folder: Path
    manifest: PluginManifest
    entry: Path
    flat: bool


class PluginManager:
    def __init__(self, context: AppContext) -> None:
        self._context = context
        self.loaded: dict[str, BasePlugin] = {}
        self._state = self._read_state()
        self.enabled: dict[str, bool] = dict(self._state)
        self.refused: dict[str, str] = {}

    @property
    def plugin_dir(self) -> Path:
        return self._context.paths.plugin_dir

    def _read_state(self) -> dict[str, bool]:
        path = self._context.paths.state_file
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning(f"ignoring unreadable plugin state {path}: {exc}")
            return {}
        enabled = raw.get("enabled") if isinstance(raw, dict) else None
        if not isinstance(enabled, dict):
            return {}
        return {str(k): bool(v) for k, v in enabled.items()}

    def _write_state(self) -> None:
        path = self._context.paths.state_file
        payload = json.dumps({"enabled": dict(sorted(self.enabled.items()))}, indent=2)
        path.write_text(payload + "\n", encoding="utf-8")

    def is_enabled(self, name: str, manifest: PluginManifest | None = None) -> bool:
        if name in self.enabled:
            return self.enabled[name]
        return bool(manifest.enabled) if manifest is not None else True

    def _refuse(self, name: str, reason: str) -> None:
        self.refused[name] = reason
        logger.error(f"failed to load plugin {name}: {reason}")

    def scan_manifests(self) -> dict[str, _Candidate]:
        """Discover candidates without importing anything.

        A dry run needs the discovery and manifest validation the loader does, but
        must not execute plugin code or run ``on_enable``. This is the half of
        ``discover()`` that only reads files.
        """
        return self._scan()

    def validate(self) -> list[str]:
        """Return manifest and dependency problems; import nothing, create nothing."""
        problems: list[str] = []
        candidates = self._scan()
        problems.extend(f"{name}: {reason}" for name, reason in sorted(self.refused.items()))
        server_side = {
            name: candidate
            for name, candidate in candidates.items()
            if candidate.manifest.has_server_half or candidate.flat
        }
        for name, candidate in sorted(server_side.items()):
            try:
                check_min_version(candidate.manifest)
            except ManifestError as exc:
                problems.append(f"{name}: {exc}")
        deps = {name: list(c.manifest.dependencies) for name, c in server_side.items()}
        try:
            resolve_load_order(deps)
        except (MissingDependencyError, CircularDependencyError) as exc:
            problems.append(f"dependencies: {exc}")
        return problems

    def _scan(self) -> dict[str, _Candidate]:
        found: dict[str, _Candidate] = {}
        plugin_dir = self.plugin_dir
        if not plugin_dir.is_dir():
            return found
        for entry in sorted(plugin_dir.iterdir()):
            if entry.name.endswith(".disabled") or entry.name.startswith("."):
                continue
            if entry.is_dir():
                if not (entry / MANIFEST_NAME).is_file():
                    continue
                try:
                    manifest = load_manifest(entry)
                except ManifestError as exc:
                    self.refused[entry.name] = str(exc)
                    logger.error(f"skipping plugin folder {entry.name}: {exc}")
                    continue
                existing = found.get(manifest.name)
                if existing is not None and existing.flat:
                    logger.warning(
                        f"flat plugin file {existing.entry.name} is shadowed by the "
                        f"folder plugin '{manifest.name}'"
                    )
                found[manifest.name] = _Candidate(
                    name=manifest.name,
                    folder=entry,
                    manifest=manifest,
                    entry=entry / manifest.entry_file,
                    flat=False,
                )
                continue
            if entry.suffix == ".py" and entry.is_file():
                existing = found.get(entry.stem)
                if existing is not None and not existing.flat:
                    logger.warning(
                        f"flat plugin file {entry.name} is shadowed by the "
                        f"folder plugin '{existing.name}'"
                    )
                    continue
                manifest = PluginManifest(name=entry.stem, type="server", entry=entry.name)
                found[entry.stem] = _Candidate(
                    name=entry.stem, folder=plugin_dir, manifest=manifest, entry=entry, flat=True
                )
        return found

    def discover(self) -> list[str]:
        self.refused.clear()
        candidates = self._scan()
        server_side = {
            name: candidate
            for name, candidate in candidates.items()
            if candidate.manifest.has_server_half or candidate.flat
        }
        if not server_side:
            logger.info(f"no server plugins found in {self.plugin_dir}")
            return []
        deps = {name: list(c.manifest.dependencies) for name, c in server_side.items()}
        try:
            order = resolve_load_order(deps)
        except (MissingDependencyError, CircularDependencyError) as exc:
            logger.error(f"plugin dependency resolution failed: {exc}; using discovery order")
            order = list(server_side)
        loaded: list[str] = []
        for name in order:
            candidate = server_side[name]
            if not self.is_enabled(name, candidate.manifest):
                logger.info(f"skipping plugin {name} (disabled; enable with /pm enable {name})")
                continue
            if self.load(name, candidates=server_side):
                loaded.append(name)
        return loaded

    def load(self, name: str, *, candidates: dict[str, _Candidate] | None = None) -> bool:
        if name in self.loaded:
            return True
        candidate = (candidates or self._scan()).get(name)
        if candidate is None:
            logger.error(f"plugin {name} not found in {self.plugin_dir}")
            return False
        try:
            check_min_version(candidate.manifest)
            plugin = self._instantiate(candidate)
        except (ManifestError, PluginLoadError) as exc:
            self._refuse(name, str(exc))
            return False
        self.refused.pop(name, None)
        self.loaded[name] = plugin
        try:
            _call_in_owner(plugin, "on_load")
        except Exception as exc:
            logger.exception(f"plugin {name}.on_load failed")
            self.loaded.pop(name, None)
            self._release(plugin)
            self._refuse(name, f"on_load raised {type(exc).__name__}: {exc}")
            return False
        if self.is_enabled(name, candidate.manifest) and not self._enable(plugin):
            self.loaded.pop(name, None)
            return False
        plugin._ensure_subs()  # the pinned log template below reads plugin.subs directly
        logger.info(
            f"loaded plugin {name} (entry={candidate.manifest.entry_file}, subs={len(plugin.subs)})"
        )
        return True

    def _instantiate(self, candidate: _Candidate) -> BasePlugin:
        module_name = f"mwrc_plugin_{candidate.name}_{candidate.entry.stem}"
        spec = importlib.util.spec_from_file_location(module_name, candidate.entry)
        if spec is None or spec.loader is None:
            raise PluginLoadError(f"cannot create a module spec for {candidate.entry}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        entry_dir = str(candidate.entry.parent)
        parked = {} if candidate.flat else _park_siblings(candidate.folder, self.plugin_dir)
        sys.path.insert(0, entry_dir)
        executed = False
        try:
            spec.loader.exec_module(module)
            executed = True
        except Exception as exc:
            sys.modules.pop(module_name, None)
            raise PluginLoadError(
                f"{candidate.entry.name} raised {type(exc).__name__}: {exc}"
            ) from exc
        finally:
            with contextlib.suppress(ValueError):
                sys.path.remove(entry_dir)
            _unpark(parked, candidate.folder, loaded=executed)
        cls = self._find_plugin_class(module, candidate)
        try:
            plugin = cls()
        except Exception as exc:
            raise PluginLoadError(
                f"{candidate.entry.name}: {cls.__name__}.__init__ raised "
                f"{type(exc).__name__}: {exc}"
            ) from exc
        plugin.name = candidate.name
        plugin.manifest = candidate.manifest
        plugin.folder = candidate.folder
        plugin.context = self._context
        return plugin

    def _find_plugin_class(self, module: Any, candidate: _Candidate) -> type[BasePlugin]:
        wanted = candidate.manifest.entry_class
        if wanted is not None:
            obj = getattr(module, wanted, None)
            if not isinstance(obj, type) or not issubclass(obj, BasePlugin):
                raise PluginLoadError(
                    f"entry '{candidate.manifest.entry}' names {wanted}, which is not a BasePlugin"
                )
            if obj is BasePlugin:
                raise PluginLoadError("entry names BasePlugin itself")
            return obj
        local: list[type[BasePlugin]] = []
        imported: list[type[BasePlugin]] = []
        for value in vars(module).values():
            if not isinstance(value, type) or not issubclass(value, BasePlugin):
                continue
            if value is BasePlugin:
                continue
            (local if value.__module__ == module.__name__ else imported).append(value)
        for bucket in (local, imported):
            if bucket:
                return bucket[0]
        raise PluginLoadError(
            f"no BasePlugin subclass in {candidate.entry.name}; set 'entry' to name one"
        )

    def _enable(self, plugin: BasePlugin) -> bool:
        if plugin.enabled:
            return True
        try:
            _call_in_owner(plugin, "on_enable")
        except Exception as exc:
            logger.exception(f"plugin {plugin.name}.on_enable failed")
            self._release(plugin)
            self._refuse(plugin.name, f"on_enable raised {type(exc).__name__}: {exc}")
            return False
        plugin.enabled = True
        self.refused.pop(plugin.name, None)
        return True

    def _release(self, plugin: BasePlugin) -> None:
        subs = plugin._ensure_subs()
        subs_left = len(subs)
        for handle in list(subs):
            remover = getattr(handle, "remove", None)
            if callable(remover):
                # A console command the plugin mounted: reclaim it too, so a
                # plugin that forgot to call CommandHandle.remove() still cannot
                # leave a dead handler on the console (or shadow /stop forever).
                try:
                    remover()
                except Exception:
                    logger.exception(f"could not remove a command of plugin {plugin.name}")
            else:
                self._context.bus.unsubscribe(handle)
        subs.clear()
        if subs_left > 0:
            logger.warning(f"unloading plugin {plugin.name} (subs_left={subs_left})")
        else:
            logger.info(f"unloading plugin {plugin.name}")

    def enable(self, name: str) -> bool:
        plugin = self.loaded.get(name)
        if plugin is None:
            logger.error(f"plugin {name} is not loaded")
            return False
        return self._enable(plugin)

    def disable(self, name: str) -> bool:
        plugin = self.loaded.get(name)
        self.enabled[name] = False
        self._write_state()
        if plugin is None:
            return False
        if plugin.enabled:
            _safe_call(plugin, "on_disable")
            plugin.enabled = False
        self._release(plugin)
        return True

    def unload(self, name: str) -> bool:
        plugin = self.loaded.pop(name, None)
        if plugin is None:
            logger.error(f"plugin {name} is not loaded")
            return False
        if plugin.enabled:
            _safe_call(plugin, "on_disable")
            plugin.enabled = False
        self._release(plugin)
        _safe_call(plugin, "on_unload")
        return True

    def reload(self, name: str) -> bool:
        was_enabled = self.is_enabled(name)
        plugin = self.loaded.get(name)
        folder = plugin.folder if plugin is not None else None
        entry = None
        if plugin is not None and plugin.manifest is not None:
            candidate_entry = plugin.folder / plugin.manifest.entry_file if plugin.folder else None
            entry = candidate_entry if folder == self.plugin_dir else None
        self.unload(name)
        if folder is not None:
            purge_plugin_modules(folder, entry=entry)
        if not self.load(name):
            return False
        if was_enabled:
            return self.enable(name)
        return True

    def set_enabled(self, name: str, enabled: bool) -> bool:
        if enabled:
            previous = self.enabled.get(name)
            self.enabled[name] = True
            ok = self.enable(name) if name in self.loaded else self.load(name)
            if not ok:
                # A plugin whose on_enable raised must not be remembered as enabled:
                # the next boot would retry it and log one more refusal every time.
                if previous is None:
                    self.enabled.pop(name, None)
                else:
                    self.enabled[name] = previous
                self._write_state()
                return False
            self._write_state()
            return True
        self.enabled[name] = False
        self._write_state()
        if name in self.loaded:
            return self.disable(name)
        return True

    def clear_override(self, name: str) -> None:
        """Forget the local enable/disable override so the manifest default wins again."""
        if self.enabled.pop(name, None) is not None:
            self._write_state()

    def reset_override(self, name: str) -> bool:
        """Return a plugin to its manifest default without recording a new override.

        Clearing the flag alone would leave the running state disagreeing with the
        manifest (enabled on disk, disabled in memory), so the runtime is moved to
        the default as well. Neither branch writes ``pluginstate.json``.
        """
        manifest = None
        plugin = self.loaded.get(name)
        if plugin is not None:
            manifest = plugin.manifest
        else:
            candidate = self._scan().get(name)
            if candidate is not None:
                manifest = candidate.manifest
        if manifest is None:
            logger.error(f"plugin {name} not found in {self.plugin_dir}")
            return False
        self.clear_override(name)
        if manifest.enabled:
            return self.load(name) if name not in self.loaded else self._enable_quietly(plugin)
        if plugin is not None:
            if plugin.enabled:
                _safe_call(plugin, "on_disable")
                plugin.enabled = False
            self._release(plugin)
        return True

    def _enable_quietly(self, plugin: BasePlugin | None) -> bool:
        if plugin is None:
            return False
        return self._enable(plugin) if not plugin.enabled else True

    def describe(self) -> list[tuple[str, bool, str]]:
        rows: list[tuple[str, bool, str]] = []
        for name, plugin in self.loaded.items():
            manifest = plugin.manifest
            kind = manifest.type if manifest is not None else "server"
            version = manifest.version if manifest is not None else "?"
            rows.append((name, plugin.enabled, f"{kind} v{version}"))
        return rows

    def unload_all(self) -> None:
        for name in list(self.loaded):
            try:
                self.unload(name)
            except Exception:
                logger.exception(f"unloading plugin {name} failed")


class PluginLoadError(Exception):
    pass


def purge_plugin_modules(folder: Path, *, entry: Path | None = None) -> None:
    """Forget every module imported from this plugin folder, bytecode included.

    A multi-file plugin resolves ``import mypkg`` once and Python caches it, so a
    reload that only re-executes the entry file keeps serving the old package
    code. Dropping the cached modules first is what makes the next import read
    the files on disk again. The bytecode goes too: CPython validates a ``.pyc``
    by source mtime (whole seconds) and size, so an edit made within the same
    second and of the same length would otherwise be ignored. The cache path comes
    from ``__cached__`` because ``PYTHONPYCACHEPREFIX`` can move it out of the
    plugin folder entirely.

    A flat plugin's folder is the plugin directory itself, so ``entry`` narrows the
    purge to that one file instead of every module living beside it.
    """
    target = folder.resolve()
    if entry is not None:
        entry_path = entry.resolve()
        cached: list[Path] = []
        for name, module in list(sys.modules.items()):
            if _module_file(module) != entry_path:
                continue
            bytecode = getattr(module, "__cached__", None)
            if isinstance(bytecode, str):
                cached.append(Path(bytecode))
            del sys.modules[name]
        for path in cached:
            path.unlink(missing_ok=True)
        importlib.invalidate_caches()
        return
    cached = []
    for name, module in list(sys.modules.items()):
        origin = _module_file(module)
        if origin is None or not origin.is_relative_to(target):
            continue
        bytecode = getattr(module, "__cached__", None)
        if isinstance(bytecode, str):
            cached.append(Path(bytecode))
        del sys.modules[name]
    for path in cached:
        path.unlink(missing_ok=True)
    if target.is_dir():
        for cache in target.rglob("__pycache__"):
            shutil.rmtree(cache, ignore_errors=True)
    importlib.invalidate_caches()
