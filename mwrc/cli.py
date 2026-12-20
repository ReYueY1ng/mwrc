from __future__ import annotations

import argparse
import asyncio
import contextlib
import errno
import os
import signal
import sys
from pathlib import Path

from loguru import logger

from mwrc import __version__
from mwrc.bus import running_loop
from mwrc.client_plugins import ClientPluginManager
from mwrc.commands import register_builtin as register_commands
from mwrc.commands.base import CommandRegistry
from mwrc.config import (
    AppConfig,
    ConfigError,
    ensure_token,
    write_default,
)
from mwrc.context import AppContext, init_context
from mwrc.doctor import run_doctor
from mwrc.events import EVENT_KINDS
from mwrc.events import register_builtin as register_events
from mwrc.hotreload import HotReload
from mwrc.paths import AppPaths
from mwrc.pluginmgr import PluginManager
from mwrc.protocol import PROTOCOL_VERSION
from mwrc.runtime import RuntimeSettings
from mwrc.server import Gateway

EVENT_KINDS = EVENT_KINDS
COMMAND_NAMES = (
    "say",
    "loadstring",
    "showmsg",
    "stop",
    "pm",
    "cpm",
    "dump",
    "help",
    "status",
    "reload-config",
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mwrc", description="Mini World remote console")
    parser.add_argument("--config", default=None, help="path to config.json")
    parser.add_argument("--host", default=None, help="bind address (overrides config)")
    parser.add_argument("--port", type=int, default=None, help="bind port (overrides config)")
    parser.add_argument("--token", default=None, help="client token (overrides config)")
    parser.add_argument("--no-hotreload", action="store_true", help="disable plugin hot reload")
    parser.add_argument("--check", action="store_true", help="validate config and exit")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="validate config, plugin manifests and built-ins without importing plugins",
    )
    parser.add_argument("--version", action="version", version=f"mwrc {__version__}")
    subparsers = parser.add_subparsers(dest="subcommand")
    doctor = subparsers.add_parser("doctor", help="diagnose the local setup")
    doctor.add_argument("--show-token", action="store_true", help="print the full token and exit")
    doctor.add_argument("--json", action="store_true", help="print the report as one JSON object")
    doctor.add_argument("--config", default=argparse.SUPPRESS, help="path to config.json")
    return parser


def resolve_paths(args: argparse.Namespace) -> AppPaths:
    paths = AppPaths.from_env()
    if args.config:
        given = Path(args.config).expanduser()
        base = given if given.is_absolute() else Path.cwd() / given
        paths = paths.with_overrides(config_file=base)
    return paths


def apply_overrides(config: AppConfig, args: argparse.Namespace) -> AppConfig:
    if args.host is not None:
        config.host = args.host
    if args.port is not None:
        config.port = args.port
    if args.token is not None:
        config.token = args.token
    return config


def load_settings(
    args: argparse.Namespace, paths: AppPaths, *, mint_token: bool
) -> tuple[AppConfig, RuntimeSettings]:
    if paths.config_file.exists():
        config, settings = AppConfig.load_with_runtime(paths.config_file)
        if mint_token and not config.token:
            config.token = ensure_token(paths.config_file)
    else:
        config = write_default(paths.config_file)
        settings = RuntimeSettings.from_config(config)
    if args.no_hotreload:
        settings.hotreload_enabled = False
    return apply_overrides(config, args), settings


def configure_logging(config: AppConfig, settings: RuntimeSettings, paths: AppPaths) -> None:
    # 去掉日志的粗体
    logger.level("TRACE", color="<cyan>")
    logger.level("DEBUG", color="<blue>")
    logger.level("INFO", color="")
    logger.level("SUCCESS", color="<green>")
    logger.level("WARNING", color="<yellow>")
    logger.level("ERROR", color="<red>")
    logger.level("CRITICAL", color="<RED>")

    logger.remove()
    logger.add(sys.stdout, level=settings.log_level, format=settings.log_format, colorize=True)
    if not settings.log_to_file:
        return
    if os.environ.get("MWRC_LOG_DIR"):
        log_dir = paths.log_dir
    else:
        log_dir = _resolve_dir(paths, settings.log_dir, paths.log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    logger.add(
        log_dir / "mwrc_{time:YYYY-MM-DD}.log",
        level=settings.log_level,
        format=settings.log_format,
        encoding="utf-8",
        rotation=config.log_rotation or None,
        retention=config.log_retention or None,
    )


def _resolve_dir(paths: AppPaths, value: str, fallback: Path) -> Path:
    if not value:
        return fallback
    candidate = Path(value).expanduser()
    return candidate if candidate.is_absolute() else paths.root / candidate


def effective_paths(paths: AppPaths, settings: RuntimeSettings) -> AppPaths:
    overrides: dict[str, str] = {}
    if settings.plugin_dir and not os.environ.get("MWRC_PLUGIN_DIR"):
        overrides["plugin_dir"] = settings.plugin_dir
    if settings.log_dir and not os.environ.get("MWRC_LOG_DIR"):
        overrides["log_dir"] = settings.log_dir
    return paths.with_overrides(**overrides) if overrides else paths


def build_app(
    config: AppConfig,
    paths: AppPaths,
    settings: RuntimeSettings | None = None,
) -> AppContext:
    settings = settings or RuntimeSettings()
    paths = effective_paths(paths, settings)
    paths.ensure_dirs()
    context = init_context(config, paths)
    context.hotreload_enabled = settings.hotreload_enabled
    context.client_path_prefix = settings.client_path_prefix
    context.plugins = PluginManager(context)
    context.client_plugins = ClientPluginManager(context)
    context.hotreload = HotReload(context)
    registry = CommandRegistry()
    register_commands(registry, context)
    register_events(context)
    context.commands.update({name: registry.get(name) for name in registry.names()})
    context.state["registry"] = registry
    context.state["builtin_commands"] = frozenset(COMMAND_NAMES)
    context.state["gateway"] = Gateway(context)
    context.state["runtime_settings"] = settings
    return context


def check(config: AppConfig, paths: AppPaths, settings: RuntimeSettings) -> int:
    context = build_app(config, paths, settings)
    asyncio.run(_discover_for_check(context))
    manager = context.require_plugins()
    refused = dict(manager.refused)
    missing_events = [kind for kind in EVENT_KINDS if context.bus.subscriber_count(kind) == 0]
    missing_commands = [name for name in COMMAND_NAMES if context.commands.get(name) is None]
    if refused or missing_events or missing_commands:
        logger.error(
            "config check failed: "
            f"refused plugins {sorted(refused)}, "
            f"missing events {missing_events}, missing commands {missing_commands}"
        )
        return 1
    try:
        config.validate_for_serve()
    except ConfigError as exc:
        logger.error(str(exc))
        return 1
    logger.info(
        f"config check passed ({paths.config_file}, protocol v{PROTOCOL_VERSION}, "
        f"{len(EVENT_KINDS)} events, {len(context.commands)} commands)"
    )
    return 0


def dry_run(config: AppConfig, paths: AppPaths) -> int:
    """Validate without importing plugin code or touching the filesystem.

    ``--check`` runs the real ``discover()`` inside a live loop so a plugin's
    ``on_enable`` sees the loop it would get from the server. That is faithful but
    has side effects. ``--dry-run`` is the CI gate: config, manifest schema, entry
    files, ``min_mwrc_version`` and dependency order, with nothing imported and no
    directory created.
    """
    problems: list[str] = []
    try:
        config.validate_for_serve()
    except ConfigError as exc:
        problems.append(str(exc))
    if not paths.plugin_dir.is_dir():
        logger.warning(
            f"plugin directory {paths.plugin_dir} does not exist; dry run assumes zero plugins"
        )
    manager = PluginManager(_dry_context(config, paths))
    problems.extend(manager.validate())
    if problems:
        for problem in problems:
            logger.error(f"dry run failed: {problem}")
        return 1
    logger.info(
        f"dry run passed ({paths.config_file}, protocol v{PROTOCOL_VERSION}, "
        f"{len(EVENT_KINDS)} events, {len(COMMAND_NAMES)} commands, nothing imported)"
    )
    return 0


def _dry_context(config: AppConfig, paths: AppPaths) -> AppContext:
    from mwrc.context import AppContext

    return AppContext(config=config, paths=paths)


async def _discover_for_check(context: AppContext) -> None:
    """Enable plugins inside a live loop, the way the server does.

    A plugin that captures :func:`mwrc.api.host_loop` in ``on_enable`` must see the
    same running loop the server would give it, so ``--check`` exercises the real
    conditions instead of refusing healthy plugins or passing broken ones.
    """
    context.host_loop = running_loop()
    context.bus.bind_loop(context.host_loop)
    context.require_plugins().discover()


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    paths = resolve_paths(args)
    if args.subcommand == "doctor":
        return run_doctor(paths, show_token=args.show_token, as_json=args.json)
    first_run = not paths.config_file.exists()
    try:
        config, settings = load_settings(args, paths, mint_token=not args.check)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    configure_logging(config, settings, paths)
    configured_paths = effective_paths(paths, settings)
    if args.dry_run:
        if first_run:
            _announce_token(config, paths)
        return dry_run(config, configured_paths)
    if args.check:
        if first_run:
            _announce_token(config, paths)
        return check(config, configured_paths, settings)
    try:
        config.validate_for_serve()
    except ConfigError as exc:
        logger.error(str(exc))
        return 2
    if first_run:
        _announce_token(config, paths)
    context = build_app(config, configured_paths, settings)
    logger.info(f"mwrc {__version__} starting on {config.host}:{config.port}")
    try:
        asyncio.run(_main_async(context))
    except OSError as exc:
        if exc.errno == errno.EADDRINUSE:
            print(
                f"error: {config.host}:{config.port} is already in use; "
                "stop the other process or pass --port",
                file=sys.stderr,
            )
            return 1
        raise
    except KeyboardInterrupt:
        return 0
    return 0


def _announce_token(config: AppConfig, paths: AppPaths) -> None:
    """Print the newly generated token to stdout, never through the log sinks.

    The file sink is already attached by the time a first run reaches here, so
    logging this line would leave the full secret in logs/ and break the
    documented rule that log files and `mwrc doctor` only show the first four
    characters.
    """
    print(
        f"token: {config.token}  "
        f"(保存于 {paths.config_file}, 之后用 'mwrc doctor --show-token' 再查看)",
        flush=True,
    )


async def _main_async(context: AppContext) -> None:
    loop = running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError, OSError):
            loop.add_signal_handler(sig, context.shutdown.set)
    await _run(context)
    logger.info("shutdown complete")


async def _run(context: AppContext) -> None:
    gateway: Gateway = context.state["gateway"]
    registry: CommandRegistry = context.state["registry"]
    from mwrc.console import Console

    await gateway.start()
    # Enable only after Gateway.start() bound the loop: a plugin's on_enable may
    # capture context.host_loop, and a loop that is not running never executes work.
    context.require_plugins().discover()
    await context.require_hotreload().start()
    try:
        await Console(context, registry).run()
    finally:
        await context.require_hotreload().stop()
        await gateway.stop()
        context.require_plugins().unload_all()


if __name__ == "__main__":
    sys.exit(main())
