from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from loguru import logger

from mwrc.manifest import MANIFEST_NAME, ManifestError, load_manifest
from mwrc.paths import within_root
from mwrc.protocol import Envelope

if TYPE_CHECKING:
    from mwrc.context import AppContext


def _is_plain_name(name: str) -> bool:
    return bool(name) and not any(sep in name for sep in ("/", "\\", "..")) and name not in {"."}


class ClientPluginManager:
    def __init__(self, context: AppContext) -> None:
        self._context = context
        self.loaded_names: set[str] = set()
        self._index: dict[str, Path] | None = None

    def reset(self) -> None:
        self.loaded_names = set()

    def invalidate(self) -> None:
        """Forget the manifest-name index; call it when the plugin dir changed."""
        self._index = None

    async def _send(self, envelope: Envelope) -> bool:
        connection = self._context.active_client
        if connection is None:
            logger.warning(f"cannot deliver {envelope.type}: client is not connected")
            return False
        from mwrc.protocol import encode

        await connection.send(encode(envelope))
        return True

    def _find(self, name: str) -> tuple[Path | None, Path | None]:
        plugin_dir = self._context.paths.plugin_dir
        if not _is_plain_name(name):
            logger.warning(f"refusing client plugin name {name!r}: path separators are not allowed")
            return None, None
        folder = plugin_dir / name
        if (folder / MANIFEST_NAME).is_file():
            return folder, folder / "client.lua"
        flat = plugin_dir / f"{name}.lua"
        if flat.is_file():
            return None, flat
        matched = self._find_by_manifest_name(plugin_dir, name)
        if matched is not None:
            return matched, matched / "client.lua"
        return None, None

    def _scoped(self, candidate: Path) -> Path | None:
        """Resolve a path and reject anything outside the plugin directory.

        A plugin folder may itself be a symlink to a checkout elsewhere; its target
        is followed, while the rest of the path still has to stay inside.
        """
        plugin_dir = self._context.paths.plugin_dir
        located = within_root(candidate, plugin_dir)
        if located is None:
            logger.warning(f"refusing client plugin path outside {plugin_dir}: {candidate}")
            return None
        return located[0]

    def _find_by_manifest_name(self, plugin_dir: Path, name: str) -> Path | None:
        """The folder whose manifest declares ``name``, or None.

        A folder is free to sit in a directory that differs from its manifest name,
        and that name is what the manager prints and the client sees. The mapping is
        built once per scan instead of re-reading every manifest per lookup.
        """
        index = self._manifest_index(plugin_dir)
        matched = index.get(name)
        if matched is None:
            return None
        duplicates = sorted(
            entry.name for entry in index.get(f"\0dup:{name}", []) if isinstance(entry, Path)
        )
        if duplicates:
            joined = ", ".join(duplicates)
            logger.warning(
                f"client plugin {name} is declared by more than one folder ({joined}); "
                f"using {matched.name}"
            )
        return matched

    def _manifest_index(self, plugin_dir: Path) -> dict[str, Any]:
        if self._index is not None:
            return self._index
        index: dict[str, Any] = {}
        try:
            entries = sorted(plugin_dir.iterdir())
        except OSError:
            self._index = index
            return index
        for entry in entries:
            if entry.name.endswith(".disabled") or entry.name.startswith("."):
                continue
            if not entry.is_dir() or not (entry / MANIFEST_NAME).is_file():
                continue
            try:
                manifest = load_manifest(entry)
            except ManifestError as exc:
                logger.warning(f"skipping plugin folder {entry.name} while indexing: {exc}")
                continue
            if manifest.name in index:
                index.setdefault(f"\0dup:{manifest.name}", []).append(entry)
            else:
                index[manifest.name] = entry
        self._index = index
        return index

    def _plugin_path(self, name: str, folder: Path | None) -> str:
        if folder is None:
            return name
        prefix = self._context.client_path_prefix
        return f"{prefix}{folder}"

    async def load(self, name: str, *, folder_path: str | Path | None = None) -> bool:
        folder: Path | None
        source: Path | None
        if folder_path is not None:
            raw_folder = Path(folder_path)
            folder = self._scoped(raw_folder)
            if folder is None:
                return False
            source = self._scoped(raw_folder / "client.lua")
        else:
            folder, source = self._find(name)
            if folder is not None and source is not None:
                source = self._scoped(source)
        if source is None or not source.is_file():
            logger.error(f"client plugin {name} has no Lua source")
            return False
        try:
            script = source.read_text(encoding="utf-8")
        except OSError as exc:
            logger.error(f"cannot read {source}: {exc}")
            return False
        sent = await self._send(
            Envelope(
                type="LoadPlugin",
                data={
                    "name": name,
                    "scriptstr": script,
                    "plugin_path": self._plugin_path(name, folder),
                },
            )
        )
        if sent:
            self.loaded_names.add(name)
        return sent

    async def unload(self, name: str) -> bool:
        sent = await self._send(Envelope(type="UnloadPlugin", data={"name": name}))
        self.loaded_names.discard(name)
        return sent

    async def enable(self, name: str) -> bool:
        return await self._send(Envelope(type="EnablePlugin", data={"name": name}))

    async def disable(self, name: str) -> bool:
        return await self._send(Envelope(type="DisablePlugin", data={"name": name}))

    async def reload(self, name: str, *, folder_path: str | Path | None = None) -> bool:
        await self.unload(name)
        return await self.load(name, folder_path=folder_path)

    async def list_remote(self) -> bool:
        return await self._send(Envelope(type="ListPlugins"))

    async def load_all(self) -> list[str]:
        if self._context.active_client is None:
            logger.warning("cannot load client plugins: no client connected")
            return []
        self.invalidate()
        loaded: list[str] = []
        batch: list[Envelope] = []
        for name, folder in self._candidates():
            source = folder if folder.is_file() else folder / "client.lua"
            try:
                script = source.read_text(encoding="utf-8")
            except OSError as exc:
                logger.error(f"cannot read {source}: {exc}")
                continue
            batch.append(
                Envelope(
                    type="LoadPlugin",
                    data={
                        "name": name,
                        "scriptstr": script,
                        "plugin_path": self._plugin_path(
                            name, None if folder.is_file() else folder
                        ),
                    },
                )
            )
            loaded.append(name)
        if not batch:
            return []
        if not await self._send_batch(batch):
            return []
        self.loaded_names.update(loaded)
        return loaded

    def _candidates(self) -> list[tuple[str, Path]]:
        """Every enabled client plugin folder, read once, in name order."""
        plugin_dir = self._context.paths.plugin_dir
        if not plugin_dir.is_dir():
            return []
        found: list[tuple[str, Path]] = []
        for entry in sorted(plugin_dir.iterdir()):
            if entry.name.endswith(".disabled") or entry.name.startswith("."):
                continue
            if not entry.is_dir() or not (entry / MANIFEST_NAME).is_file():
                continue
            try:
                manifest = load_manifest(entry)
            except ManifestError as exc:
                logger.error(f"skipping client plugin {entry.name}: {exc}")
                continue
            if manifest.type not in ("client", "both") or not manifest.enabled:
                continue
            if not (entry / "client.lua").is_file():
                logger.warning(f"client plugin {manifest.name} has no client.lua")
                continue
            found.append((manifest.name, entry))
        for flat in sorted(plugin_dir.glob("*.lua")):
            if flat.name.startswith("."):
                continue
            found.append((flat.stem, flat))
        return found

    async def _send_batch(self, envelopes: list[Envelope]) -> bool:
        from mwrc.protocol import encode

        connection = self._context.active_client
        if connection is None:
            logger.warning("cannot deliver LoadPlugin: client is not connected")
            return False
        await connection.send("[" + ",".join(encode(item) for item in envelopes) + "]")
        return True
