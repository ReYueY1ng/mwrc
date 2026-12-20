from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest
from pydantic import ValidationError

from mwrc.config import AppConfig, ConfigError, ensure_token, write_default

LEGACY_CONFIG = {
    "logtofile": True,
    "loglevel": "INFO",
    "logpath": "./logs/",
    "logformat": "<level>{message}</level>",
    "bindaddr": "0.0.0.0",
    "bindport": 11499,
    "client_path_prefix": "Z:/",
    "hotreload_enabled": False,
}


def test_unknown_key_is_rejected_with_path_and_line(tmp_path: Path) -> None:
    target = tmp_path / "c.json"
    target.write_text('{\n    "port": 11455,\n    "typo": 1\n}\n', encoding="utf-8")
    with pytest.raises(ConfigError) as raised:
        AppConfig.load(target)
    message = str(raised.value)
    assert "typo" in message
    assert f"{target}:3" in message


def test_unknown_key_direct_construction() -> None:
    with pytest.raises(ValidationError) as raised:
        AppConfig(foo=1)
    assert "foo" in str(raised.value)


def test_invalid_json_reports_line(tmp_path: Path) -> None:
    target = tmp_path / "c.json"
    target.write_text('{\n    "port": ,\n}\n', encoding="utf-8")
    with pytest.raises(ConfigError) as raised:
        AppConfig.load(target)
    assert f"{target}:2" in str(raised.value)


def test_missing_file_reports_path(tmp_path: Path) -> None:
    with pytest.raises(ConfigError) as raised:
        AppConfig.load(tmp_path / "nope.json")
    assert "nope.json" in str(raised.value)


def test_legacy_config_still_loads(tmp_path: Path) -> None:
    target = tmp_path / "config.json"
    target.write_text(json.dumps(LEGACY_CONFIG), encoding="utf-8")
    config, runtime = AppConfig.load_with_runtime(target)
    assert config.host == "0.0.0.0"
    assert config.port == 11499
    assert config.token == ""
    assert config.log_to_file is True
    assert config.log_level == "INFO"
    assert config.log_dir == "./logs/"
    assert config.log_format == "<level>{message}</level>"
    assert config.client_path_prefix == "Z:/"
    assert config.hotreload_enabled is False
    assert runtime.hotreload_enabled is False
    assert runtime.client_path_prefix == "Z:/"
    assert runtime.log_to_file is True
    assert runtime.log_dir == "./logs/"


def test_runtime_keys_are_part_of_the_strict_model(tmp_path: Path) -> None:
    assert set(AppConfig.model_fields) == {
        "host",
        "port",
        "token",
        "allowed_origins",
        "allow_unauthenticated_loopback",
        "max_message_bytes",
        "log_rotation",
        "log_retention",
        "log_to_file",
        "log_level",
        "log_dir",
        "log_format",
        "plugin_dir",
        "client_path_prefix",
        "hotreload_enabled",
        "hotreload_debounce_ms",
        "protocol_version",
    }
    target = tmp_path / "config.json"
    target.write_text(json.dumps(LEGACY_CONFIG), encoding="utf-8")
    dumped = AppConfig.load(target).dump_json()
    assert "loglevel" not in dumped
    assert dumped["log_level"] == "INFO"


def test_modern_runtime_keys_load_and_mirror_into_runtime_settings(tmp_path: Path) -> None:
    target = tmp_path / "config.json"
    target.write_text(
        json.dumps(
            {
                "log_to_file": False,
                "log_level": "DEBUG",
                "log_dir": "var/logs",
                "log_format": "{message}",
                "plugin_dir": "my-plugins",
                "client_path_prefix": "Z:/",
                "hotreload_enabled": False,
                "hotreload_debounce_ms": 125,
            }
        ),
        encoding="utf-8",
    )
    config, runtime = AppConfig.load_with_runtime(target)
    assert config.log_to_file is False
    assert config.log_level == "DEBUG"
    assert config.log_dir == "var/logs"
    assert config.log_format == "{message}"
    assert config.plugin_dir == "my-plugins"
    assert config.client_path_prefix == "Z:/"
    assert config.hotreload_enabled is False
    assert config.hotreload_debounce_ms == 125
    assert runtime.log_to_file is False
    assert runtime.log_level == "DEBUG"
    assert runtime.log_dir == "var/logs"
    assert runtime.log_format == "{message}"
    assert runtime.plugin_dir == "my-plugins"
    assert runtime.client_path_prefix == "Z:/"
    assert runtime.hotreload_enabled is False
    assert runtime.hotreload_debounce_ms == 125


def test_negative_hotreload_debounce_is_rejected(tmp_path: Path) -> None:
    target = tmp_path / "config.json"
    target.write_text('{"hotreload_debounce_ms": -1}', encoding="utf-8")
    with pytest.raises(ConfigError):
        AppConfig.load(target)


def test_new_config_json_still_forbids_unknown_keys(tmp_path: Path) -> None:
    target = tmp_path / "config.json"
    target.write_text('{"host": "127.0.0.1"}', encoding="utf-8")
    assert AppConfig.load(target).host == "127.0.0.1"


def test_explicit_host_wins_over_bindaddr(tmp_path: Path) -> None:
    target = tmp_path / "config.json"
    target.write_text('{"host": "127.0.0.1", "bindaddr": "0.0.0.0"}', encoding="utf-8")
    assert AppConfig.load(target).host == "127.0.0.1"


def test_legacy_runtime_keys_do_not_break_the_load(tmp_path: Path) -> None:
    target = tmp_path / "config.json"
    target.write_text(json.dumps(LEGACY_CONFIG), encoding="utf-8")
    _, runtime = AppConfig.load_with_runtime(target)
    assert runtime.log_level == "INFO"
    assert runtime.log_format == "<level>{message}</level>"


def test_write_default_creates_a_missing_parent_dir(tmp_path: Path) -> None:
    target = tmp_path / "data" / "mwrc" / "config.json"
    config = write_default(target)
    assert target.is_file()
    assert config.token
    assert stat.S_IMODE(os.stat(target).st_mode) == 0o600


def test_write_default_is_idempotent_and_mode_0600(tmp_path: Path) -> None:
    target = tmp_path / "c.json"
    first = write_default(target)
    mode = stat.S_IMODE(os.stat(target).st_mode)
    second = write_default(target)
    assert first.token == second.token
    assert len(first.token) == 43
    assert mode == 0o600
    payload = json.loads(target.read_text(encoding="utf-8"))
    assert payload["token"] == first.token
    assert "bindaddr" not in payload


TOKEN_SHAPES = {
    # token is the last key: a textual insert would leave a trailing comma
    "token_last": '{\n  "host": "127.0.0.1",\n  "port": 11455,\n  "token": ""\n}\n',
    # the whole object on one line: an inserted line would land outside it
    "single_line": '{"host":"127.0.0.1","port":11599,"token":""}\n',
    # the shape the old implementation handled
    "token_middle": '{\n    "host": "127.0.0.1",\n    "token": "",\n    "loglevel": "DEBUG"\n}\n',
}


@pytest.mark.parametrize("shape", sorted(TOKEN_SHAPES))
def test_ensure_token_keeps_every_other_key_for_every_shape(tmp_path: Path, shape: str) -> None:
    target = tmp_path / "config.json"
    target.write_text(TOKEN_SHAPES[shape], encoding="utf-8")
    before = json.loads(TOKEN_SHAPES[shape])
    token = ensure_token(target)
    after = json.loads(target.read_text(encoding="utf-8"))
    assert len(token) == 43
    assert after["token"] == token
    assert {k: v for k, v in after.items() if k != "token"} == {
        k: v for k, v in before.items() if k != "token"
    }
    assert AppConfig.load(target).token == token


def test_ensure_token_preserves_mode(tmp_path: Path) -> None:
    target = tmp_path / "config.json"
    target.write_text('{"token": ""}\n', encoding="utf-8")
    os.chmod(target, 0o640)
    ensure_token(target)
    assert stat.S_IMODE(os.stat(target).st_mode) == 0o640


def test_ensure_token_keeps_an_existing_token(tmp_path: Path) -> None:
    target = tmp_path / "config.json"
    target.write_text('{"token": "keep-me"}\n', encoding="utf-8")
    assert ensure_token(target) == "keep-me"
    assert "keep-me" in target.read_text(encoding="utf-8")


def test_ensure_token_creates_a_missing_file(tmp_path: Path) -> None:
    target = tmp_path / "config.json"
    token = ensure_token(target)
    assert len(token) == 43
    assert AppConfig.load(target).token == token


def test_validate_for_serve_refuses_empty_token_on_public_host() -> None:
    with pytest.raises(ConfigError) as raised:
        AppConfig(host="0.0.0.0").validate_for_serve()
    assert "token is empty" in str(raised.value)
    assert "mwrc doctor" in str(raised.value)


def test_validate_for_serve_allows_opt_in_loopback() -> None:
    AppConfig(host="127.0.0.1", allow_unauthenticated_loopback=True).validate_for_serve()
    with pytest.raises(ConfigError):
        AppConfig(host="127.0.0.1").validate_for_serve()


def test_validate_for_serve_accepts_any_host_with_a_token() -> None:
    AppConfig(host="0.0.0.0", token="abc").validate_for_serve()


def test_redacted_token_shows_first_four() -> None:
    assert AppConfig(token="abcdefghij").redacted_token() == "abcd…"
    assert AppConfig().redacted_token() == ""


def test_non_object_config_is_rejected(tmp_path: Path) -> None:
    target = tmp_path / "c.json"
    target.write_text("[]", encoding="utf-8")
    with pytest.raises(ConfigError):
        AppConfig.load(target)
