"""Gate tests for tools/build_client.py.

The Lua sources are the single origin of client/MWRCClient.lua: a stale or
hand-edited bundle would ship code the tests never saw, so the gate is that the
tracked bundle is byte-identical to a fresh build and that every source file
participates in it.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BUILD = ROOT / "tools" / "build_client.py"
BUNDLE = ROOT / "client" / "MWRCClient.lua"
LUA_DIR = ROOT / "client" / "lua"
MAIN = ROOT / "client" / "Main.lua"

LUAC = shutil.which("luac5.1") or ""
LUAJIT = shutil.which("luajit") or ""

needs_luac = pytest.mark.skipif(not LUAC, reason="luac5.1 (Lua 5.1) is required")
needs_luajit = pytest.mark.skipif(not LUAJIT, reason="luajit is required")


def run_build(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(BUILD), *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_bundle_is_up_to_date() -> None:
    result = run_build("--check")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "up to date" in result.stdout


@needs_luac
def test_bundle_parses_as_lua_51() -> None:
    result = subprocess.run([LUAC, "-p", str(BUNDLE)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


LUA_SOURCES = [*(p.name for p in sorted(LUA_DIR.glob("*.lua"))), "../Main.lua"]


@pytest.mark.parametrize("source", LUA_SOURCES)
@needs_luac
def test_every_source_parses_as_lua_51(source: str) -> None:
    path = LUA_DIR / source
    result = subprocess.run([LUAC, "-p", str(path.resolve())], capture_output=True, text=True)
    assert result.returncode == 0, f"{path}: {result.stderr}"


def test_bundle_contains_every_source_verbatim() -> None:
    bundle = BUNDLE.read_text(encoding="utf-8")
    for path in [*sorted(LUA_DIR.glob("*.lua")), MAIN]:
        body = path.read_text(encoding="utf-8").rstrip("\n")
        assert body in bundle, f"{path.name} is not embedded in the bundle"


def test_check_fails_after_appending_a_comment_to_a_source() -> None:
    source = LUA_DIR / "events.lua"
    original = source.read_bytes()
    try:
        source.write_bytes(original + b"\n-- stale-bundle probe\n")
        result = run_build("--check")
    finally:
        source.write_bytes(original)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "stale" in result.stderr


def test_check_fails_when_bundle_missing(tmp_path: Path) -> None:
    backup = tmp_path / "MWRCClient.lua"
    shutil.copy2(BUNDLE, backup)
    try:
        BUNDLE.unlink()
        result = run_build("--check")
    finally:
        shutil.copy2(backup, BUNDLE)
    assert result.returncode == 1
    assert "missing" in result.stderr


def test_unlisted_source_fails_the_build() -> None:
    stray = LUA_DIR / "zz_stray_probe.lua"
    try:
        stray.write_text("return {}\n")
        result = run_build("--check")
    finally:
        stray.unlink(missing_ok=True)
    assert result.returncode == 1
    assert "unlisted source files" in result.stderr


@needs_luac
def test_build_is_byte_identical_across_runs() -> None:
    first = run_build()
    assert first.returncode == 0, first.stdout + first.stderr
    one = BUNDLE.read_bytes()
    second = run_build()
    assert second.returncode == 0, second.stdout + second.stderr
    assert BUNDLE.read_bytes() == one


@needs_luajit
def test_bundle_runs_and_publishes_the_public_surface(tmp_path: Path) -> None:
    probe = tmp_path / "probe.lua"
    probe.write_text(
        """
_G.threadpool = { env = {}, work = function(_, fn) return fn() end }
_G.AccountManager = { getUin = function() return 1 end, getNickName = function() return "n" end }
_G.ChatContentFrameEvent = function() return true end
_G.LuaWebSocketMgr = {
    openLuaWebSocket = function() return {} end,
    closeLuaWebSocket = function() end,
}
_G.SecurityMgr = { native = { loadstring = loadstring } }
assert(loadfile("client/MWRCClient.lua"))()
assert(type(_G.MWRCClient) == "table")
assert(type(_G.MWRCWebSocket) == "table")
assert(type(_G.MWRC.loadstring) == "function")
assert(type(_G.MWRCClient.dump) == "function")
assert(type(_G.MWRCClient.dump_to_file) == "function")
assert(type(_G.MWRCClient.pluginMgr.loadPlugin) == "function")
assert(type(_G.MWRCClient.eventMgr.addEvent) == "function")
print("PROBE_OK")
"""
    )
    result = subprocess.run(
        [LUAJIT, str(probe)], cwd=ROOT, capture_output=True, text=True, timeout=120
    )
    assert result.returncode == 0, result.stderr
    assert "PROBE_OK" in result.stdout
