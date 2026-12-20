from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from mwrc.config import AppConfig

LOOPBACK_HOSTS = ("127.0.0.1", "::1", "localhost")
DEFAULT_LOG_FORMAT = (
    "<green>{time:%Y-%m-%d %H:%M:%S}</green> | <level>{level}</level> | <level>{message}</level>"
)


@dataclass
class RuntimeSettings:
    """Effective operational settings derived from config.json and CLI flags.

    These values are persisted in ``config.json`` as ordinary keys; the CLI
    copies them here so its flags (``--no-hotreload``) can override the file
    without rewriting it.
    """

    log_to_file: bool = True
    log_level: str = "INFO"
    log_dir: str = ""
    log_format: str = DEFAULT_LOG_FORMAT
    plugin_dir: str = ""
    client_path_prefix: str = ""
    hotreload_enabled: bool = True
    hotreload_debounce_ms: int = 500

    @classmethod
    def from_config(cls, config: AppConfig | Any) -> RuntimeSettings:
        return cls(
            log_to_file=bool(config.log_to_file),
            log_level=str(config.log_level),
            log_dir=str(config.log_dir),
            log_format=str(config.log_format),
            plugin_dir=str(config.plugin_dir),
            client_path_prefix=str(config.client_path_prefix),
            hotreload_enabled=bool(config.hotreload_enabled),
            hotreload_debounce_ms=int(config.hotreload_debounce_ms),
        )
