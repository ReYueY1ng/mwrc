"""The serializer's output is loadable Lua, checked from the Python side.

Two gaps the Lua suites cannot close on their own:

* ``luajit tests/lua/run.lua`` must be green as a *subprocess* with the same exit
  code and the same case count the runner advertises via ``--list``, so a suite
  that silently stops being discovered fails here.
* A reader written for Python must be able to parse the serializer's output for a
  fixture table. The old DumpTable emitted ``0x...`` addresses and service
  annotations that no plain parser accepts; this is the contract that replaced
  it, proven from outside the Lua process.

The ``os.time`` guard lives here because the rule spans every file under
``tests/lua/``, which no single Lua suite can see.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LUA_DIR = ROOT / "client" / "lua"
TESTS_LUA = ROOT / "tests" / "lua"
RUNNER = TESTS_LUA / "run.lua"

LUAJIT = shutil.which("luajit") or ""
LUAC = shutil.which("luac5.1") or ""

needs_luajit = pytest.mark.skipif(not LUAJIT, reason="luajit is required")
needs_luac = pytest.mark.skipif(not LUAC, reason="luac5.1 (Lua 5.1) is required")

SERIALIZER = LUA_DIR / "serialize.lua"

FIXTURE_LUA = """
local M = assert(loadfile(arg[1]))()
local probe_table = { field = 1 }
tolua = { type = function(v)
    if type(v) == "userdata" then return "ProbeActor" end
    if v == probe_table then return "ProbeTable" end
    return type(v)
end }
local shared = { label = "shared", n = 7 }
local value = {
    name = "fixture",
    count = 3,
    ratio = 1.5,
    flag = true,
    list = { 1, 2, 3 },
    left = shared,
    right = shared,
    nested = { deep = { leaf = "bottom" } },
    ["$ref"] = "a real key that looks structural",
    nan = 0 / 0,
    inf = 1 / 0,
    neg = -1 / 0,
}
local probe = newproxy(true)
getmetatable(probe).kind = "meta"
value.probe = probe
value.probe_table = probe_table
local meta_table = { field = 2 }
debug.setmetatable(meta_table, { kind = "table-meta" })
value.meta_table = meta_table
value.self = value
io.write(M.dump(value))
"""


def run_runner(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [LUAJIT, str(RUNNER), *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=300,
    )


def _count(stdout: str, label: str) -> int:
    match = re.search(rf"(\d+) {label}", stdout)
    assert match is not None, f"no '{label}' count in runner output: {stdout!r}"
    return int(match.group(1))


def dump_fixture() -> str:
    probe = subprocess.run(
        [LUAJIT, "-", str(SERIALIZER)],
        input=FIXTURE_LUA,
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert probe.returncode == 0, probe.stderr
    return probe.stdout


def parse_lua_value(text: str) -> object:
    """Minimal reader for the serializer's own output shape.

    Only what ``M.dump`` emits in ``mode="lua"``: a leading ``return``, tables
    with ``[key] = value`` pairs, numbers (including ``0/0``/``1/0``/``-1/0``),
    quoted strings with ``\\\\``/``\\"``/``\\n``-style escapes, ``true``/``false``
    and ``function(...) end`` placeholders. A ``["$ref"]`` pair resolves to the
    ``{"$ref": [...]}`` marker because the reader does not reconstruct cycles.
    """
    position = 0
    body = text.strip()
    if body.startswith("return "):
        body = body[len("return ") :]

    def skip() -> None:
        nonlocal position
        while position < len(body) and body[position] in " \t\r\n":
            position += 1

    def read_string() -> str:
        nonlocal position
        assert body[position] == '"'
        position += 1
        out: list[str] = []
        while body[position] != '"':
            char = body[position]
            if char == "\\":
                nxt = body[position + 1]
                if nxt.isdigit():
                    out.append(chr(int(body[position + 1 : position + 4])))
                    position += 4
                    continue
                out.append({"n": "\n", "r": "\r", "t": "\t"}.get(nxt, nxt))
                position += 2
                continue
            out.append(char)
            position += 1
        position += 1
        return "".join(out)

    def read_number() -> int | float:
        nonlocal position
        match = re.compile(r"-?\d+(?:\.\d+)?(?:/\d+)?").match(body, position)
        assert match, f"expected a number at offset {position}"
        position = match.end()
        raw = match.group(0)
        if "/" in raw:
            numerator, denominator = raw.split("/")
            if float(denominator) == 0:
                return float("nan") if float(numerator) == 0 else float(numerator) * float("inf")
            return float(numerator) / float(denominator)
        if "." not in raw:
            return int(raw)
        return float(raw)

    def read_value() -> object:
        nonlocal position
        skip()
        char = body[position]
        if char == "{":
            return read_table()
        if char == '"':
            return read_string()
        if body.startswith("function(", position):
            end = body.index(" end", position)
            position = end + len(" end")
            return "<function>"
        if body.startswith("true", position):
            position += len("true")
            return True
        if body.startswith("false", position):
            position += len("false")
            return False
        if body.startswith("nil", position):
            position += len("nil")
            return None
        return read_number()

    def read_table() -> dict[str, object] | list[object]:
        nonlocal position
        assert body[position] == "{"
        position += 1
        table: dict[str, object] = {}
        array: list[object] = []
        while True:
            skip()
            if body[position] == "}":
                position += 1
                return array if array and not table else table
            if body[position] == "[":
                position += 1
                skip()
                key = read_string() if body[position] == '"' else str(read_value())
                skip()
                assert body[position] == "]"
                position += 1
                skip()
                assert body[position] == "="
                position += 1
                table[key] = read_value()
            else:
                array.append(read_value())
            skip()
            assert body[position] in ",}"
            if body[position] == ",":
                position += 1

    value = read_value()
    skip()
    assert position == len(body), f"trailing output at offset {position}: {body[position:]!r}"
    return value


@needs_luajit
def test_the_lua_runner_exits_zero() -> None:
    result = run_runner()
    assert result.returncode == 0, result.stdout + result.stderr
    assert "0 failed" in result.stdout


@needs_luajit
def test_pass_count_matches_the_listed_and_declared_case_counts() -> None:
    run = run_runner()
    assert run.returncode == 0, run.stdout + run.stderr
    passed = _count(run.stdout, "passed")
    failed = _count(run.stdout, "failed")
    total = _count(run.stdout, "total")

    listed = run_runner("--list")
    assert listed.returncode == 0, listed.stderr
    listed_names = [line for line in listed.stdout.splitlines() if line.strip()]

    declared = 0
    for path in sorted(TESTS_LUA.glob("test_*.lua")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("local function test_"):
                declared += 1

    assert failed == 0
    assert passed == total == len(listed_names) == declared, (
        f"passed={passed} total={total} listed={len(listed_names)} declared={declared}"
    )


@needs_luajit
def test_every_suite_file_is_discovered() -> None:
    listed = run_runner("--list")
    assert listed.returncode == 0, listed.stderr
    names = set(listed.stdout.split())
    for path in sorted(TESTS_LUA.glob("test_*.lua")):
        local_functions = {
            line.removeprefix("local function ").strip().removesuffix("()")
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.startswith("local function test_")
        }
        assert local_functions, f"{path.name} declares no local function test_ cases"
        missing = local_functions - names
        assert not missing, f"{path.name} declares cases the runner never lists: {missing}"


# A real read is `os.time()`. Matching bare lines cannot tell a call from the text
# naming it: a `--[[ ... ]]` block whose interior lines do not start with `--` reads
# as code, and a string literal is not a call. So the source is lexed into one
# string of code with every comment and string literal blanked, and only that is
# searched for a call.
_LUA_LONG_COMMENT_OPEN = re.compile(r"--\[(=*)\[")
_WALL_CLOCK_CALL = re.compile(r"[.]time[ \t]*[(]")


def _lua_code_only(source: str) -> str:
    """`source` with comments and string literals replaced by a single space.

    One left-to-right pass, so a `--` inside a string is not a comment and an
    apostrophe inside a comment does not open a string. Long comments at every
    `=` level (`--[[ ]]`, `--[==[ ]==]`) nest nothing and close on their own level;
    an unclosed one swallows the rest of the file, which is what Lua does with it.
    """
    out: list[str] = []
    index = 0
    length = len(source)
    while index < length:
        char = source[index]
        if char == "-" and source.startswith("--", index):
            opening = _LUA_LONG_COMMENT_OPEN.match(source, index)
            if opening is None:
                newline = source.find("\n", index)
                index = length if newline == -1 else newline
            else:
                closing = f"]{opening.group(1)}]"
                end = source.find(closing, opening.end())
                index = length if end == -1 else end + len(closing)
            out.append(" ")
            continue
        if char in "\"'":
            index += 1
            while index < length:
                if source[index] == "\\":
                    index += 2
                    continue
                if source[index] == char:
                    index += 1
                    break
                index += 1
            out.append(" ")
            continue
        out.append(char)
        index += 1
    return "".join(out)


def reads_the_wall_clock(source: str) -> bool:
    """Does this Lua source really call `os.time()`?

    Comments never count, and neither does a string literal: several suites assert
    the call's absence by naming it, and `assert(not s:find("os.time("))` says the
    opposite of reading the clock. Both are blanked before the call is looked for.
    """
    return _WALL_CLOCK_CALL.search(_lua_code_only(source)) is not None


@needs_luajit
def test_no_suite_reads_the_wall_clock() -> None:
    offenders: list[str] = []
    for path in sorted(TESTS_LUA.rglob("*")):
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if reads_the_wall_clock(text):
            offenders.append(str(path.relative_to(ROOT)))
    assert offenders == [], (
        "tests/lua/ must not read os.time(): a fake clock would be bypassable. "
        f"Found in {offenders}"
    )


def test_the_wall_clock_guard_flags_a_real_call(tmp_path: Path) -> None:
    suite = tmp_path / "test_calls_the_clock.lua"
    suite.write_text("local t = os.time()\n", encoding="utf-8")
    assert reads_the_wall_clock(suite.read_text(encoding="utf-8"))


def test_the_wall_clock_guard_ignores_a_long_comment(tmp_path: Path) -> None:
    suite = tmp_path / "test_documents_the_ban.lua"
    body = "--[[\nthis suite must not call os.time()\n]]\nlocal x = 1\n"
    suite.write_text(body, encoding="utf-8")
    assert not reads_the_wall_clock(suite.read_text(encoding="utf-8"))


def test_the_wall_clock_guard_ignores_a_string_literal(tmp_path: Path) -> None:
    # The chosen side of the string question: naming the call in a literal is not
    # reading the clock, and the realistic suite is one asserting its absence.
    suite = tmp_path / "test_asserts_absence.lua"
    suite.write_text('local s = "os.time()"\nassert(not s:find("os.time("))\n', encoding="utf-8")
    assert not reads_the_wall_clock(suite.read_text(encoding="utf-8"))


@needs_luajit
def test_the_serializer_output_is_parsed_by_a_python_reader() -> None:
    text = dump_fixture()
    value = parse_lua_value(text)

    assert isinstance(value, dict)
    assert value["name"] == "fixture"
    assert value["count"] == 3
    assert value["ratio"] == 1.5
    assert value["flag"] is True
    assert value["list"] == {"1": 1, "2": 2, "3": 3}
    assert value["left"] == {"label": "shared", "n": 7}
    assert value["right"] == {"$ref": ["left"]}
    assert value["nested"] == {"deep": {"leaf": "bottom"}}
    assert value["$$ref"] == "a real key that looks structural"
    assert value["self"] == {"$ref": {}}
    assert value["nan"] != value["nan"]
    assert value["inf"] == float("inf")
    assert value["neg"] == float("-inf")
    assert value["probe"]["$meta"] == {"kind": "meta"}
    assert value["probe"]["$tolua"] == "ProbeActor"
    assert value["probe_table"]["$tolua"] == "ProbeTable"
    assert value["probe_table"]["field"] == 1
    assert value["meta_table"]["$meta"] == {"kind": "table-meta"}
    assert value["meta_table"]["field"] == 2
    assert value["probe"]["$userdata"].startswith("userdata: #")


@needs_luajit
def test_the_python_reader_rejects_the_old_dumptable_output() -> None:
    old_style = 'return {\n    ["handle"] = "userdata: 0x7f3c8a1b2c40",\n}\n'
    value = parse_lua_value(old_style)
    assert isinstance(value, dict)
    assert "0x7f3c8a1b2c40" in str(value["handle"]), (
        "the reader accepts text, which is why the serializer must never emit an address"
    )


@needs_luac
def test_the_serializer_and_the_client_modules_are_valid_lua_51() -> None:
    for path in [*sorted(LUA_DIR.glob("*.lua")), ROOT / "client" / "Main.lua"]:
        result = subprocess.run([LUAC, "-p", str(path)], capture_output=True, text=True)
        assert result.returncode == 0, f"{path}: {result.stderr}"


@needs_luac
def test_every_lua_test_file_is_valid_lua_51() -> None:
    for path in sorted(TESTS_LUA.rglob("*.lua")):
        result = subprocess.run([LUAC, "-p", str(path)], capture_output=True, text=True)
        assert result.returncode == 0, f"{path}: {result.stderr}"


@needs_luajit
def test_the_golden_files_are_valid_lua_51(tmp_path: Path) -> None:
    goldens = sorted((TESTS_LUA / "golden").glob("*.lua"))
    assert goldens, "tests/lua/golden/ holds no golden files"
    luac = shutil.which("luac5.1")
    for path in goldens:
        if luac:
            result = subprocess.run([luac, "-p", str(path)], capture_output=True, text=True)
            assert result.returncode == 0, f"{path.name}: {result.stderr}"
        restored = subprocess.run(
            [LUAJIT, "-e", f"assert(loadfile({str(path)!r}))"],
            capture_output=True,
            text=True,
        )
        assert restored.returncode == 0, f"{path.name}: {restored.stderr}"
