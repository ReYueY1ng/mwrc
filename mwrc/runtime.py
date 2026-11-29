from __future__ import annotations

from dataclasses import dataclass
from typing import Any

LOOPBACK_HOSTS = ("127.0.0.1", "::1", "localhost")
DEFAULT_LOG_FORMAT = (
    "<green>{time:%Y-%m-%d %H:%M:%S}</green> | <level>{level}</level> | <level>{message}</level>"
)


@dataclass
class RuntimeSettings:
    """Operational knobs that live outside config.json's documented key set.

    A pre-2.0 config.json carries them (logtofile/loglevel/logpath/logformat/
    plugin_dir/client_path_prefix/hotreload_enabled); the CLI seeds this object
    from those keys and from its own flags, and nothing writes them back.
    """

    log_to_file: bool = True
    log_level: str = "INFO"
    log_path: str = ""
    log_format: str = DEFAULT_LOG_FORMAT
    plugin_dir: str = ""
    client_path_prefix: str = ""
    hotreload_enabled: bool = True

    @classmethod
    def from_legacy(cls, legacy: dict[str, Any]) -> RuntimeSettings:
        settings = cls()
        if "logtofile" in legacy:
            settings.log_to_file = bool(legacy["logtofile"])
        if "loglevel" in legacy:
            settings.log_level = str(legacy["loglevel"])
        if "logpath" in legacy:
            settings.log_path = str(legacy["logpath"])
        if "logformat" in legacy:
            settings.log_format = str(legacy["logformat"])
        if "plugin_dir" in legacy:
            settings.plugin_dir = str(legacy["plugin_dir"])
        if "client_path_prefix" in legacy:
            settings.client_path_prefix = str(legacy["client_path_prefix"])
        if "hotreload_enabled" in legacy:
            settings.hotreload_enabled = bool(legacy["hotreload_enabled"])
        return settings
