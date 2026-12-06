from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

MANIFEST_NAME = "manifest.json"
DEFAULT_ENTRY = "server.py"
PERMISSIONS = frozenset({"fs.read", "fs.write", "commands.override", "network", "game.write"})
_VERSION_PART = re.compile(r"\d+")


class ManifestError(Exception):
    pass


class PluginManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    type: Literal["server", "client", "both"] = "both"
    description: str = ""
    version: str = "1.0.0"
    author: str = ""
    dependencies: list[str] = []
    enabled: bool = True
    min_mwrc_version: str = ""
    entry: str = DEFAULT_ENTRY
    permissions: list[str] = []

    @field_validator("name")
    @classmethod
    def _name_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("name must be a non-empty string")
        return value

    @field_validator("permissions")
    @classmethod
    def _permissions_are_known(cls, value: list[str]) -> list[str]:
        unknown = sorted(set(value) - PERMISSIONS)
        if unknown:
            raise ValueError(f"unknown permission(s) {unknown}; allowed: {sorted(PERMISSIONS)}")
        return list(dict.fromkeys(value))

    @field_validator("entry")
    @classmethod
    def _entry_is_a_file(cls, value: str) -> str:
        if "/" in value or "\\" in value or value in {".", ".."} or not value.strip():
            raise ValueError("entry must be a file name inside the plugin folder, e.g. server.py")
        return value

    @property
    def entry_file(self) -> str:
        return self.entry.split(":", 1)[0]

    @property
    def entry_class(self) -> str | None:
        _, _, class_name = self.entry.partition(":")
        return class_name or None

    @property
    def has_server_half(self) -> bool:
        return self.type in ("server", "both")

    def allows(self, permission: str) -> bool:
        return permission in self.permissions


def load_manifest(folder: str | Path) -> PluginManifest:
    folder_path = Path(folder)
    manifest_path = folder_path / MANIFEST_NAME
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ManifestError(f"{folder_path.name}: cannot read manifest: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ManifestError(f"{folder_path.name}: invalid manifest JSON: {exc.msg}") from exc
    if not isinstance(raw, dict):
        raise ManifestError(f"{folder_path.name}: manifest must be a JSON object")
    try:
        manifest = PluginManifest.model_validate(raw)
    except ValidationError as exc:
        first = exc.errors()[0]
        key = ".".join(str(part) for part in first["loc"]) or "<root>"
        raise ManifestError(f"{folder_path.name}: {first['msg']} (field '{key}')") from exc
    entry_path = folder_path / manifest.entry_file
    if manifest.has_server_half and not entry_path.is_file():
        raise ManifestError(
            f"{folder_path.name}: entry '{manifest.entry_file}' does not exist in {folder_path}"
        )
    return manifest


def _parts(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in _VERSION_PART.findall(version))


def version_satisfies(required: str, actual: str) -> bool:
    if not required:
        return True
    wanted = _parts(required)
    have = _parts(actual)
    width = max(len(wanted), len(have))
    return have + (0,) * (width - len(have)) >= wanted + (0,) * (width - len(wanted))


def check_min_version(manifest: PluginManifest) -> None:
    from mwrc import __version__

    if not version_satisfies(manifest.min_mwrc_version, __version__):
        raise ManifestError(
            f"plugin {manifest.name} requires mwrc >= {manifest.min_mwrc_version}, "
            f"this is {__version__}"
        )
