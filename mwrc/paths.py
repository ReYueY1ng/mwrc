from __future__ import annotations

import os
from dataclasses import dataclass, replace
from pathlib import Path

from loguru import logger

ENV_CONFIG = "MWRC_CONFIG"
ENV_LOG_DIR = "MWRC_LOG_DIR"
ENV_PLUGIN_DIR = "MWRC_PLUGIN_DIR"


def _resolve(root: Path, value: str | Path) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = root / path
    return path.resolve()


@dataclass(frozen=True)
class AppPaths:
    root: Path
    config_file: Path
    log_dir: Path
    plugin_dir: Path
    state_file: Path

    @classmethod
    def from_env(cls, root: Path | None = None) -> AppPaths:
        base = Path(root).resolve() if root is not None else Path(__file__).resolve().parent.parent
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
