from __future__ import annotations

import asyncio
import socket
import sys
from pathlib import Path

from loguru import logger

from mwrc.config import AppConfig, ConfigError
from mwrc.manifest import MANIFEST_NAME
from mwrc.paths import AppPaths
from mwrc.protocol import PROTOCOL_VERSION, Envelope, ProtocolError, decode, encode

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_BAD_CONFIG = 2


def count_plugins(paths: AppPaths) -> int:
    if not paths.plugin_dir.is_dir():
        return 0
    total = 0
    for entry in paths.plugin_dir.iterdir():
        if entry.name.startswith(".") or entry.name.endswith(".disabled"):
            continue
        is_folder_plugin = entry.is_dir() and (entry / MANIFEST_NAME).is_file()
        is_flat_plugin = entry.is_file() and entry.suffix == ".py"
        if is_folder_plugin or is_flat_plugin:
            total += 1
    return total


def port_is_listening(config: AppConfig) -> bool:
    try:
        with socket.create_connection((config.host, config.port), timeout=1.0):
            return True
    except OSError:
        return False


async def probe_client(config: AppConfig) -> tuple[bool, str]:
    from websockets.asyncio.client import connect

    url = f"ws://{config.host}:{config.port}"
    try:
        async with connect(url, open_timeout=2.0, close_timeout=1.0) as websocket:
            hello = Envelope(
                type="hello",
                data={"token": config.token, "protocol": PROTOCOL_VERSION, "probe": True},
            )
            await websocket.send(encode(hello))
            raw = await asyncio.wait_for(websocket.recv(), 2.0)
    except Exception as exc:
        return False, type(exc).__name__
    try:
        envelope = decode(raw)
    except ProtocolError:
        return False, "unreadable reply"
    if envelope.type == "hello_ok":
        return True, "ok"
    return False, str(envelope.data.get("code", envelope.type))


def run_doctor(paths: AppPaths, *, show_token: bool = False) -> int:
    config_path = paths.config_file
    try:
        config = AppConfig.load(config_path)
    except ConfigError as exc:
        print(f"config: {config_path} (invalid: {exc})")
        return EXIT_BAD_CONFIG
    if show_token:
        print(config.token)
        return EXIT_OK

    ok = True
    try:
        config.validate_for_serve()
    except ConfigError as exc:
        print(f"config: {config_path} (refused: {exc})")
        ok = False
    else:
        print(f"config: {config_path}")
    plugins = count_plugins(paths)
    if paths.plugin_dir.is_dir():
        print(f"plugin_dir: {paths.plugin_dir} ({plugins} plugins)")
    else:
        print(f"plugin_dir: {paths.plugin_dir} (missing)")
        ok = False
    if port_is_listening(config):
        connected, detail = asyncio.run(probe_client(config))
        print(f"client: {'connected' if connected else 'disconnected'}")
        if not connected:
            logger.debug(f"handshake probe failed: {detail}")
    else:
        print("client: disconnected")
        logger.debug(f"nothing is listening on {config.host}:{config.port}")
    print(f"token: {config.redacted_token()} (use --show-token for the full value)")
    print(
        f"inject: Injector.exe --token {config.redacted_token()} "
        f"--host {config.host} --port {config.port}"
    )
    if config.protocol_version != PROTOCOL_VERSION:
        ok = False
    return EXIT_OK if ok else EXIT_FAIL


def main(argv: list[str], paths: AppPaths) -> int:
    return run_doctor(paths, show_token="--show-token" in argv)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], AppPaths.from_env()))


def _normalize(path: str) -> Path:
    return Path(path).expanduser().resolve()
