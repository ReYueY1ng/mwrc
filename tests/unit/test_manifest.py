from __future__ import annotations

import json
from pathlib import Path

import pytest

from mwrc.manifest import (
    DEFAULT_ENTRY,
    ManifestError,
    PluginManifest,
    check_min_version,
    load_manifest,
    version_satisfies,
)


def write(folder: Path, payload: dict[str, object]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "manifest.json").write_text(json.dumps(payload), encoding="utf-8")
    (folder / "server.py").write_text("from mwrc.api import BasePlugin\n", encoding="utf-8")
    return folder


def test_minimal_manifest_defaults(tmp_path: Path) -> None:
    manifest = load_manifest(write(tmp_path / "P", {"name": "P", "type": "both"}))
    assert manifest.entry == DEFAULT_ENTRY == "server.py"
    assert manifest.entry_class is None
    assert manifest.enabled is True
    assert manifest.has_server_half is True


def test_entry_file_and_class_are_split(tmp_path: Path) -> None:
    folder = tmp_path / "P"
    folder.mkdir()
    (folder / "manifest.json").write_text(
        json.dumps({"name": "P", "type": "server", "entry": "plugin.py:Impl"}),
        encoding="utf-8",
    )
    (folder / "plugin.py").write_text("", encoding="utf-8")
    manifest = load_manifest(folder)
    assert manifest.entry_file == "plugin.py"
    assert manifest.entry_class == "Impl"


def test_entry_must_name_a_file_not_a_path(tmp_path: Path) -> None:
    with pytest.raises(ManifestError):
        load_manifest(
            write(tmp_path / "P", {"name": "P", "type": "server", "entry": "sub/plugin.py"})
        )


def test_entry_must_exist_for_a_server_half(tmp_path: Path) -> None:
    folder = write(tmp_path / "P", {"name": "P", "type": "server", "entry": "plugin.py"})
    with pytest.raises(ManifestError) as raised:
        load_manifest(folder)
    assert "plugin.py" in str(raised.value)


def test_client_only_plugin_needs_no_entry_file(tmp_path: Path) -> None:
    folder = tmp_path / "C"
    folder.mkdir()
    (folder / "manifest.json").write_text(
        json.dumps({"name": "C", "type": "client"}), encoding="utf-8"
    )
    manifest = load_manifest(folder)
    assert manifest.has_server_half is False


def test_unknown_field_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ManifestError) as raised:
        load_manifest(write(tmp_path / "P", {"name": "P", "type": "both", "colour": "red"}))
    assert "colour" in str(raised.value)


def test_invalid_type_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ManifestError) as raised:
        load_manifest(write(tmp_path / "P", {"name": "P", "type": "daemon"}))
    assert "type" in str(raised.value)
    assert "P" in str(raised.value)


def test_missing_name_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ManifestError):
        load_manifest(write(tmp_path / "P", {"type": "both"}))


def test_invalid_json_is_reported(tmp_path: Path) -> None:
    folder = tmp_path / "P"
    folder.mkdir()
    (folder / "manifest.json").write_text("{", encoding="utf-8")
    with pytest.raises(ManifestError) as raised:
        load_manifest(folder)
    assert "invalid manifest JSON" in str(raised.value)


@pytest.mark.parametrize(
    ("required", "actual", "expected"),
    [
        ("", "2.0.0", True),
        ("2.0.0", "2.0.0", True),
        ("2.1", "2.0.0", False),
        ("1.9.9", "2.0.0", True),
        ("2.0.0", "99.0.0", True),
        ("99.0.0", "2.0.0", False),
    ],
)
def test_version_satisfies(required: str, actual: str, expected: bool) -> None:
    assert version_satisfies(required, actual) is expected


def test_check_min_version_names_both_versions() -> None:
    manifest = PluginManifest(name="Future", type="server", min_mwrc_version="99.0.0")
    with pytest.raises(ManifestError) as raised:
        check_min_version(manifest)
    text = str(raised.value)
    assert "99.0.0" in text
    assert "2.0.0" in text


def test_unknown_permission_is_rejected(tmp_path: Path) -> None:
    import json

    from mwrc.manifest import MANIFEST_NAME, ManifestError, load_manifest

    folder = tmp_path / "P"
    folder.mkdir()
    (folder / "server.py").write_text("", encoding="utf-8")
    (folder / MANIFEST_NAME).write_text(
        json.dumps({"name": "P", "permissions": ["root.everything"]}), encoding="utf-8"
    )
    with pytest.raises(ManifestError) as raised:
        load_manifest(folder)
    assert "root.everything" in str(raised.value)


def test_known_permissions_are_deduplicated(tmp_path: Path) -> None:
    import json

    from mwrc.manifest import MANIFEST_NAME, load_manifest

    folder = tmp_path / "P"
    folder.mkdir()
    (folder / "server.py").write_text("", encoding="utf-8")
    (folder / MANIFEST_NAME).write_text(
        json.dumps({"name": "P", "permissions": ["fs.read", "fs.read", "network"]}),
        encoding="utf-8",
    )
    manifest = load_manifest(folder)
    assert manifest.permissions == ["fs.read", "network"]
    assert manifest.allows("network")
    assert not manifest.allows("commands.override")
