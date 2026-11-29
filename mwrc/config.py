from __future__ import annotations

import json
import os
import secrets
from pathlib import Path
from typing import Any

from loguru import logger
from pydantic import BaseModel, ConfigDict, ValidationError, model_validator

from mwrc.runtime import RuntimeSettings

LOOPBACK_HOSTS = ("127.0.0.1", "::1", "localhost")
TOKEN_MISSING_ERROR = (
    "token is empty; run 'mwrc doctor' to print the generated token or set one in config.json"
)
LEGACY_BIND_KEYS = {"bindaddr": "host", "bindport": "port"}
LEGACY_RUNTIME_KEYS = (
    "logtofile",
    "loglevel",
    "logpath",
    "logformat",
    "plugin_dir",
    "client_path_prefix",
    "hotreload_enabled",
)


class ConfigError(Exception):
    def __init__(self, message: str, *, path: Path | None = None, line: int | None = None) -> None:
        self.path = path
        self.line = line
        prefix = f"{path}:{line if line is not None else 1}: " if path is not None else ""
        super().__init__(prefix + message)


class AppConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    host: str = "127.0.0.1"
    port: int = 11455
    token: str = ""
    allowed_origins: list[str] = []
    allow_unauthenticated_loopback: bool = False
    max_message_bytes: int = 1_048_576
    log_rotation: str = "10 MB"
    log_retention: str = "14 days"
    protocol_version: int = 1

    @model_validator(mode="after")
    def _check_port(self) -> AppConfig:
        if not 0 <= self.port <= 65535:
            raise ValueError("port must be between 0 and 65535")
        return self

    @classmethod
    def from_mapping(cls, raw: dict[str, Any]) -> AppConfig:
        migrated = migrate_legacy(raw)
        try:
            return cls.model_validate(migrated)
        except ValidationError as exc:
            first = exc.errors()[0]
            key = ".".join(str(part) for part in first["loc"]) or "<root>"
            raise ConfigError(f"{first['msg']} (key '{key}')") from exc

    @classmethod
    def load(cls, path: str | Path) -> AppConfig:
        return cls.load_with_runtime(path)[0]

    @classmethod
    def load_with_runtime(cls, path: str | Path) -> tuple[AppConfig, RuntimeSettings]:
        config_path = Path(path)
        try:
            text = config_path.read_text(encoding="utf-8")
        except OSError as exc:
            raise ConfigError(
                f"cannot read config: {exc.strerror or exc}", path=config_path
            ) from exc
        try:
            raw = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ConfigError(
                f"invalid JSON: {exc.msg}", path=config_path, line=exc.lineno
            ) from exc
        if not isinstance(raw, dict):
            raise ConfigError("config must be a JSON object", path=config_path, line=1)
        try:
            config = cls.from_mapping(raw)
        except ConfigError as exc:
            raise ConfigError(str(exc), path=config_path, line=_find_line(text, str(exc))) from exc
        return config, RuntimeSettings.from_legacy(_legacy_values(raw))

    def validate_for_serve(self) -> None:
        if self.token:
            return
        if self.host in LOOPBACK_HOSTS and self.allow_unauthenticated_loopback:
            return
        raise ConfigError(TOKEN_MISSING_ERROR)

    def redacted_token(self) -> str:
        return f"{self.token[:4]}…" if self.token else ""

    def dump_json(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


def migrate_legacy(raw: dict[str, Any]) -> dict[str, Any]:
    migrated = dict(raw)
    for legacy, modern in LEGACY_BIND_KEYS.items():
        if legacy in migrated:
            value = migrated.pop(legacy)
            if modern not in raw and value is not None:
                migrated[modern] = value
    for key in LEGACY_RUNTIME_KEYS:
        migrated.pop(key, None)
    return migrated


def _legacy_values(raw: dict[str, Any]) -> dict[str, Any]:
    return {key: raw[key] for key in LEGACY_RUNTIME_KEYS if key in raw}


def _find_line(text: str, message: str) -> int:
    start = message.find("(key '")
    if start == -1:
        return 1
    key = message[start + len("(key '") :].split("'", 1)[0]
    needle = f'"{key}"'
    for number, line in enumerate(text.splitlines(), start=1):
        if needle in line:
            return number
    return 1


def write_default(path: str | Path) -> AppConfig:
    config_path = Path(path)
    if config_path.exists():
        return AppConfig.load(config_path)
    config = AppConfig(token=secrets.token_urlsafe(32))
    payload = json.dumps(config.dump_json(), indent=2, ensure_ascii=False)
    descriptor = os.open(config_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(payload + "\n")
    os.chmod(config_path, 0o600)
    return config


def ensure_token(path: str | Path) -> str:
    config_path = Path(path)
    if not config_path.exists():
        return write_default(config_path).token
    current = AppConfig.load(config_path)
    if current.token:
        return current.token
    token = secrets.token_urlsafe(32)
    text = config_path.read_text(encoding="utf-8")
    mode = os.stat(config_path).st_mode & 0o777
    config_path.write_text(_with_token_line(text, token), encoding="utf-8")
    os.chmod(config_path, mode)
    logger.info(f"generated a new token and wrote it to {config_path}")
    return token


def _with_token_line(text: str, token: str) -> str:
    lines = text.splitlines(keepends=True)
    for index, line in enumerate(lines):
        if line.lstrip().startswith('"token"'):
            indent = line[: len(line) - len(line.lstrip())]
            ending = "\n" if line.endswith("\n") else ""
            lines[index] = f'{indent}"token": "{token}",{ending}'
            return "".join(lines)
    for index, line in enumerate(lines):
        if line.lstrip().startswith("{"):
            added = f'  "token": "{token}",\n'
            if line.rstrip().endswith("{"):
                lines.insert(index + 1, added)
            else:
                lines[index] = line.rstrip("\n") + "\n" + added
            return "".join(lines)
    raise ConfigError("config has no opening brace", line=1)
