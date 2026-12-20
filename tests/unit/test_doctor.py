from __future__ import annotations

from pathlib import Path

from mwrc.doctor import EXIT_BAD_CONFIG, EXIT_FAIL, EXIT_OK, count_plugins, run_doctor


def good_config(root: Path, **overrides: object) -> None:
    import json

    payload = {"host": "127.0.0.1", "port": 1, "token": "abcdefghijklmnop"}
    payload.update(overrides)
    (root / "config.json").write_text(json.dumps(payload), encoding="utf-8")


def test_doctor_prints_the_fixed_five_line_template(paths, capsys) -> None:
    paths.root.mkdir(parents=True, exist_ok=True)
    paths.plugin_dir.mkdir(parents=True)
    good_config(paths.root)
    code = run_doctor(paths)
    out = capsys.readouterr().out.splitlines()
    assert len(out) == 5
    labels = [line.split(":", 1)[0] for line in out]
    assert labels == ["config", "plugin_dir", "client", "token", "inject"]
    assert code == EXIT_OK


def test_doctor_token_line_is_redacted(paths, capsys) -> None:
    paths.root.mkdir(parents=True, exist_ok=True)
    paths.plugin_dir.mkdir(parents=True)
    good_config(paths.root)
    run_doctor(paths)
    out = capsys.readouterr().out
    assert "abcd…" in out
    assert "abcdefghijklmnop" not in out


def test_doctor_show_token_prints_only_the_token(paths, capsys) -> None:
    paths.root.mkdir(parents=True, exist_ok=True)
    good_config(paths.root)
    assert run_doctor(paths, show_token=True) == EXIT_OK
    assert capsys.readouterr().out == "abcdefghijklmnop\n"


def test_doctor_exit_2_on_unparseable_config(paths, capsys) -> None:
    paths.root.mkdir(parents=True, exist_ok=True)
    paths.config_file.write_text("{ nope", encoding="utf-8")
    assert run_doctor(paths) == EXIT_BAD_CONFIG
    assert "config:" in capsys.readouterr().out


def test_doctor_exit_1_when_the_token_is_missing_on_a_public_host(paths, capsys) -> None:
    paths.root.mkdir(parents=True, exist_ok=True)
    paths.plugin_dir.mkdir(parents=True)
    good_config(paths.root, token="", host="0.0.0.0")
    assert run_doctor(paths) == EXIT_FAIL
    assert "refused" in capsys.readouterr().out


def test_doctor_reports_a_missing_plugin_dir(paths, capsys) -> None:
    paths.root.mkdir(parents=True, exist_ok=True)
    good_config(paths.root)
    code = run_doctor(paths)
    assert code == EXIT_FAIL
    assert "(missing)" in capsys.readouterr().out


def test_count_plugins_ignores_disabled_and_client_only_files(paths) -> None:
    paths.plugin_dir.mkdir(parents=True)
    (paths.plugin_dir / "A").mkdir()
    (paths.plugin_dir / "A" / "manifest.json").write_text('{"name": "A"}', encoding="utf-8")
    (paths.plugin_dir / "B.disabled").mkdir()
    (paths.plugin_dir / "B.disabled" / "manifest.json").write_text('{"name": "B"}')
    (paths.plugin_dir / "flat.py").write_text("", encoding="utf-8")
    (paths.plugin_dir / "note.txt").write_text("", encoding="utf-8")
    assert count_plugins(paths) == 2


def test_doctor_json_reports_the_same_facts(paths, capsys) -> None:
    import json

    paths.root.mkdir(parents=True, exist_ok=True)
    paths.plugin_dir.mkdir(parents=True)
    good_config(paths.root)
    code = run_doctor(paths, as_json=True)
    payload = json.loads(capsys.readouterr().out)
    assert code == EXIT_OK
    assert payload["exit_code"] == EXIT_OK
    assert payload["config"]["ok"] is True
    assert payload["plugin_dir"]["plugins"] == 0
    assert payload["client"]["connected"] is False
    assert payload["token"] == "abcd…"
    assert "abcdefghijklmnop" not in json.dumps(payload)


def test_doctor_json_marks_a_broken_config(paths, capsys) -> None:
    import json

    paths.root.mkdir(parents=True, exist_ok=True)
    paths.config_file.write_text("{ nope", encoding="utf-8")
    assert run_doctor(paths, as_json=True) == EXIT_BAD_CONFIG
    payload = json.loads(capsys.readouterr().out)
    assert payload["config"]["ok"] is False


def test_doctor_uses_plugin_dir_from_config(paths, monkeypatch, capsys) -> None:
    import json

    monkeypatch.delenv("MWRC_PLUGIN_DIR", raising=False)
    paths.root.mkdir(parents=True, exist_ok=True)
    configured = paths.root / "configured-plugins"
    configured.mkdir()
    good_config(paths.root, plugin_dir="configured-plugins")
    assert run_doctor(paths) == EXIT_OK
    assert f"plugin_dir: {configured.resolve()}" in capsys.readouterr().out
    assert run_doctor(paths, as_json=True) == EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["plugin_dir"]["path"] == str(configured.resolve())
