from __future__ import annotations

import os
import sys
from dataclasses import dataclass, replace
from pathlib import Path

from loguru import logger

ENV_CONFIG = "MWRC_CONFIG"
ENV_LOG_DIR = "MWRC_LOG_DIR"
ENV_PLUGIN_DIR = "MWRC_PLUGIN_DIR"

APP_DIR_NAME = "mwrc"


def _is_source_checkout(base: Path) -> bool:
    """True when ``base`` is the repository, not an installed package's parent.

    Both markers ship only in the source tree; a wheel carries just the ``mwrc``
    package, so an installed copy can never mistake site-packages for a checkout.
    Editable installs (``pip install -e .``) point ``__file__`` back at the repo and
    therefore keep the checkout layout.
    """
    return (base / "pyproject.toml").is_file() and (base / "client" / "Main.lua").is_file()


def user_data_dir() -> Path:
    """Per-user directory for config/logs/plugins/state when mwrc is installed."""
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
        return base / APP_DIR_NAME
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_DIR_NAME
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg) if xdg and Path(xdg).is_absolute() else Path.home() / ".local" / "share"
    return base / APP_DIR_NAME


def _default_root() -> Path:
    package_parent = Path(__file__).resolve().parent.parent
    if _is_source_checkout(package_parent):
        return package_parent
    return user_data_dir()


def _resolve(root: Path, value: str | Path) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = root / path
    return path.resolve()


def within_root(path: Path | str, root: Path | str) -> tuple[Path, tuple[str, ...]] | None:
    """Resolve *path* under *root* and return it with the parts below *root*.

    An entry directly under *root* may be a symlink (a plugin installed from a
    checkout elsewhere); it still belongs to *root*, so only what sits below it has
    to stay put. ``..`` is normalised away before the check, so a path that climbs
    out of *root* is refused even when its target exists.
    """
    path = Path(path)
    root = Path(root)
    resolved = path.resolve()
    base = Path(os.path.abspath(root))
    try:
        parts = Path(os.path.abspath(path)).relative_to(base).parts
    except ValueError:
        resolved_root = root.resolve()
        if resolved.is_relative_to(resolved_root):
            return resolved, resolved.relative_to(resolved_root).parts
        return None
    if not parts:
        return resolved, ()
    entry = base / parts[0]
    if entry.is_symlink():
        if resolved.is_relative_to(entry.resolve()):
            return resolved, parts
        return None
    resolved_root = root.resolve()
    if resolved.is_relative_to(resolved_root):
        return resolved, resolved.relative_to(resolved_root).parts
    return None


@dataclass(frozen=True)
class AppPaths:
    root: Path
    config_file: Path
    log_dir: Path
    plugin_dir: Path
    state_file: Path

    @classmethod
    def from_env(cls, root: Path | None = None) -> AppPaths:
        base = Path(root).resolve() if root is not None else _default_root().resolve()
        config = os.environ.get(ENV_CONFIG)
        log_dir = os.environ.get(ENV_LOG_DIR)
        plugin_dir = os.environ.get(ENV_PLUGIN_DIR)
        return cls(
            root=base,
            config_file=_resolve(base, config) if config else base / "config.json",
            log_dir=_resolve(base, log_dir) if log_dir else base / "logs",
            plugin_dir=_resolve(base, plugin_dir) if plugin_dir else base / "plugins",
            state_file=base / "pluginstate.json",
        )

    def with_overrides(
        self,
        *,
        config_file: str | Path | None = None,
        log_dir: str | Path | None = None,
        plugin_dir: str | Path | None = None,
    ) -> AppPaths:
        return replace(
            self,
            config_file=_resolve(self.root, config_file) if config_file else self.config_file,
            log_dir=_resolve(self.root, log_dir) if log_dir else self.log_dir,
            plugin_dir=_resolve(self.root, plugin_dir) if plugin_dir else self.plugin_dir,
        )

    def ensure_dirs(self) -> bool:
        """Create the runtime dirs; a missing plugin dir warns once and is never fatal."""
        self.log_dir.mkdir(parents=True, exist_ok=True)
        if self.plugin_dir.is_dir():
            return False
        self.plugin_dir.mkdir(parents=True, exist_ok=True)
        logger.warning(
            f"plugin directory {self.plugin_dir} did not exist; created it "
            "(no plugins will load until one is added)"
        )
        return True
