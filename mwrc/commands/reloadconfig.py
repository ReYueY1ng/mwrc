from __future__ import annotations

from typing import TYPE_CHECKING

from loguru import logger

from mwrc.commands.base import BaseCommand

if TYPE_CHECKING:
    from mwrc.context import AppContext

LIVE_KEYS = (
    "token",
    "allowed_origins",
    "log_rotation",
    "log_retention",
    "protocol_version",
    "log_to_file",
    "log_level",
    "log_dir",
    "log_format",
)
LOGGING_KEYS = (
    "log_rotation",
    "log_retention",
    "log_to_file",
    "log_level",
    "log_dir",
    "log_format",
)
RESTART_KEYS = (
    "host",
    "port",
    "max_message_bytes",
    "allow_unauthenticated_loopback",
    "plugin_dir",
    "client_path_prefix",
    "hotreload_enabled",
    "hotreload_debounce_ms",
)


class ReloadConfigCommand(BaseCommand):
    command = "reload-config"
    usage = "/reload-config"
    description = "re-read config.json and apply the keys that can change without a restart"

    async def handle(self, text: str, context: AppContext) -> None:
        from mwrc.config import AppConfig, ConfigError
        from mwrc.runtime import RuntimeSettings

        path = context.paths.config_file
        try:
            loaded = AppConfig.load(path)
        except ConfigError as exc:
            logger.error(f"reload-config: {exc}")
            return
        current = context.config
        settings = context.state.get("runtime_settings") or RuntimeSettings.from_config(current)
        changed: list[str] = []
        needs_restart: list[str] = []
        for key in LIVE_KEYS:
            new_value = getattr(loaded, key)
            if getattr(current, key) != new_value:
                setattr(current, key, new_value)
                if hasattr(settings, key):
                    setattr(settings, key, new_value)
                changed.append(key)
        for key in RESTART_KEYS:
            if getattr(current, key) != getattr(loaded, key):
                needs_restart.append(key)
        if changed:
            if any(key in LOGGING_KEYS for key in changed):
                from mwrc.cli import configure_logging

                configure_logging(current, settings, context.paths)
            logger.info(f"reload-config: applied {', '.join(changed)}")
        else:
            logger.info("reload-config: no live key changed")
        if needs_restart:
            logger.warning(
                f"reload-config: {', '.join(needs_restart)} changed but needs a restart "
                "(host/port/max_message_bytes/plugin_dir/hotreload are fixed at startup)"
            )
