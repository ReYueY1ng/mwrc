-- tests/lua/test_dump_file.lua
--
-- Suite for M.dump_to_file in client/lua/serialize.lua plus the golden files
-- under tests/lua/golden/.
--
-- Two properties are load-bearing and neither is visible from the serializer's
-- own suite:
--   1. The file it writes is *loadable Lua* - accepted by `luac5.1 -p` and by
--      loadfile - because the whole point of replacing DumpTable was that its
--      output was not. Every golden here is compared after being written to a
--      file the same way the console's /dump --file does it.
--   2. The write path degrades instead of raising when the sandbox has no
--      `io.open`: the UGC face of the game ships an empty `io` table, so
--      `dump_to_file` must return `nil, err` there, never an error.
--
-- Goldens are the serializer's own bytes: each file under tests/lua/golden/ is
-- exactly what `M.dump_to_file(fixture, <that golden path>)` writes for the
-- fixture named in its test. Regenerating after an intentional serializer
-- change therefore means re-running that same call, and git then shows the
-- pinned bytes as a readable diff. The compare is byte-for-byte and names the
-- golden file plus the first differing byte offset, so a one-byte corruption is
-- diagnostic.

local ROOT = _G.MWRC_TEST_ROOT or "."
local DIR = _G.MWRC_TEST_DIR or "tests/lua"
local GOLDEN = DIR .. "/golden"

local M = assert(loadfile(ROOT .. "/client/lua/serialize.lua"))()

local TMP = "/tmp/mwrc-dump-file-test"

local function eq(got, want, what)
    if got ~= want then
        error(string.format("%s: expected %s, got %s", what, tostring(want), tostring(got)), 2)
    end
end

local function truthy(value, what)
    if not value then error(what .. " is falsy", 2) end
end

local function contains(hay, needle, what)
    if not hay:find(needle, 1, true) then
        error(string.format("%s: %q not found", what, needle), 2)
    end
end

local function readFile(path)
    local f = io.open(path, "rb")
    if not f then
        error("cannot read " .. path .. " (the golden file is missing)", 2)
    end
    local data = f:read("*a")
    f:close()
    return data
end

local function runShell(cmd)
    local pipe = io.popen(cmd)
    if not pipe then return false, "io.popen unavailable" end
    local out = pipe:read("*a") or ""
    local ok = pipe:close()
    return ok == true, out
end

local function shq(s)
    return string.format("%q", s)
end

local function removeIfPresent(path)
    local f = io.open(path, "rb")
    if f then
        f:close()
        os.remove(path)
    end
end

-- A golden compare that reports the golden name and the first differing offset.
local function goldenMatch(name, actual, what)
    local path = GOLDEN .. "/" .. name
    local expected = readFile(path)
    if actual == expected then
        return
    end
    local limit = math.min(#actual, #expected)
    local offset = limit + 1
    for i = 1, limit do
        if actual:byte(i) ~= expected:byte(i) then
            offset = i
            break
        end
    end
    error(string.format(
        "%s: %s (%s) differs from the golden at byte %d (golden %d bytes, actual %d bytes)",
        what, name, path, offset, #expected, #actual
    ), 2)
end

local function writeThroughDump(value, path)
    local got, err = M.dump_to_file(value, path)
    if got ~= path then
        error(string.format("dump_to_file(%s) wrote nothing: %s", path, tostring(err)), 2)
    end
    return readFile(path)
end

-- Fixtures live here rather than in dump_fixtures.lua because that file is
-- shared with test_serialize.lua; the goldens below must pin values that suite
-- does not already pin, so a regression shows up in exactly one place.
local function fixtureCycle()
    local shared = { label = "shared", n = 7 }
    local fixture = {
        alpha = 1,
        list = { 1, 2, 3 },
        left = shared,
        right = shared,
        ["$ref"] = "reserved key that must be escaped",
        nan = 0 / 0,
        inf = 1 / 0,
        neg = -1 / 0,
        flag = true,
        root = {
            child = {
                leaf = "bottom",
            },
        },
    }
    fixture.self = fixture
    return fixture
end

local function fixtureMixedKeys()
    return {
        text = "value",
        [true] = "boolean key",
        [3] = "three",
        [1.5] = "one and a half",
        nested = { ["$truncated"] = "a real key named like a marker" },
        fn = function(a, b) return a end,
    }
end

local function fixtureTruncatedArray()
    local big = {}
    for i = 1, 10000 do big[i] = i end
    return big
end

local function test_dump_to_file_writes_loadable_lua()
    removeIfPresent(TMP .. "-loadable.lua")
    local value = { name = "written", list = { 1, 2 }, nested = { k = "v" } }

    local path, err = M.dump_to_file(value, TMP .. "-loadable.lua")
    eq(path, TMP .. "-loadable.lua", "the written path is returned")
    eq(err, nil, "no error is returned")

    local ok, detail = runShell("luac5.1 -p " .. shq(path))
    truthy(ok, "luac5.1 accepts the dumped file: " .. tostring(detail))

    local restored = assert(loadfile(path), "the dumped file loads back")()
    eq(restored.name, "written", "string round-trips")
    eq(restored.list[2], 2, "array round-trips")
    eq(restored.nested.k, "v", "nested field round-trips")
    os.remove(path)
end

local function test_dump_to_file_returns_nil_and_err_without_io_open()
    local saved = _G.io
    _G.io = {}
    local path, err = M.dump_to_file({ a = 1 }, TMP .. "-no-io.lua")
    _G.io = saved

    eq(path, nil, "no path is returned")
    truthy(type(err) == "string" and err ~= "", "an error string is returned")
    contains(err, "io.open", "the error names the missing primitive")
end

local function test_dump_to_file_returns_nil_and_err_without_an_io_table()
    local saved = _G.io
    _G.io = nil
    local path, err = M.dump_to_file({ a = 1 }, TMP .. "-no-io2.lua")
    _G.io = saved

    eq(path, nil, "no path is returned")
    truthy(type(err) == "string", "an error string is returned")
    contains(err, "io.open", "the error names the missing primitive")
end

local function test_dump_to_file_refuses_an_unwritable_path()
    local path, err = M.dump_to_file({ a = 1 }, "/nonexistent-directory-mwrc/x.lua")
    eq(path, nil, "an unwritable path returns nil")
    truthy(type(err) == "string", "with an error string")
    contains(err, "cannot open", "the error names the open failure")
end

local function test_dump_to_file_refuses_an_empty_path()
    local path, err = M.dump_to_file({ a = 1 }, "")
    eq(path, nil, "an empty path returns nil")
    contains(err, "path", "the error names the argument")
end

local function test_the_file_cap_is_larger_than_the_preview_cap()
    removeIfPresent(TMP .. "-cap.lua")
    local big = {}
    for i = 1, 3000 do big["key" .. string.format("%04d", i)] = string.rep("x", 40) end
    local preview = M.dump(big, { max_items = 5000 })
    truthy(#preview <= M.DEFAULTS.max_bytes, "the console preview respects 64 KiB")
    contains(preview, "truncated", "the preview is truncated by the byte cap")

    local path = TMP .. "-cap.lua"
    local got, err = M.dump_to_file(big, path, { max_items = 5000 })
    eq(got, path, "dump_to_file returns the path: " .. tostring(err))
    local text = readFile(path)
    truthy(#text > M.DEFAULTS.max_bytes, "the file is not cut at the preview cap")
    truthy(#text <= M.FILE_MAX_BYTES, "the file respects the 8 MiB file cap")
    truthy(loadstring(text) ~= nil, "the file is loadable Lua")
    os.remove(path)
end

local function test_golden_cycle_is_byte_identical()
    removeIfPresent(TMP .. "-cycle.lua")
    local text = writeThroughDump(fixtureCycle(), TMP .. "-cycle.lua")
    goldenMatch("nested_cycle.lua", text, "cycle fixture")
    local _, addresses = text:gsub("0x%x+", "")
    eq(addresses, 0, "no raw 0x address survives")
    contains(text, '["self"] = { ["$ref"] = {} }', "the cycle back-references the root")
    contains(text, '["right"] = { ["$ref"] = {"left"} }', "the shared child is a path back-ref")
    os.remove(TMP .. "-cycle.lua")
end

local function test_golden_mixed_keys_is_byte_identical()
    removeIfPresent(TMP .. "-mixed.lua")
    local text = writeThroughDump(fixtureMixedKeys(), TMP .. "-mixed.lua")
    goldenMatch("mixed_keys.lua", text, "mixed-key fixture")
    contains(text, '["$$truncated"]', "a real $-prefixed key is escaped")
    os.remove(TMP .. "-mixed.lua")
end

local function test_golden_truncated_array_is_byte_identical()
    removeIfPresent(TMP .. "-trunc.lua")
    local text = writeThroughDump(fixtureTruncatedArray(), TMP .. "-trunc.lua")
    goldenMatch("truncated_array.lua", text, "truncated array fixture")
    contains(text, "truncated: 200 of 10000 items", "the golden pins the truncation notice")
    os.remove(TMP .. "-trunc.lua")
end

local function test_every_golden_parses_as_lua_51()
    local names = { "nested_cycle.lua", "mixed_keys.lua", "truncated_array.lua" }
    for i = 1, #names do
        local path = GOLDEN .. "/" .. names[i]
        local ok, detail = runShell("luac5.1 -p " .. shq(path))
        truthy(ok, names[i] .. " must be valid Lua 5.1: " .. tostring(detail))
        truthy(loadfile(path) ~= nil, names[i] .. " must load")
    end
end

local function test_a_missing_golden_names_the_file()
    local ok, err = pcall(goldenMatch, "absent_golden.lua", "return 1\n", "probe")
    truthy(not ok, "a missing golden must fail the comparison")
    local message = tostring(err)
    truthy(message:find("absent_golden.lua", 1, true) ~= nil, "the error names the golden")
    truthy(message:find("missing", 1, true) ~= nil, "the error says it is missing")
end

local function test_a_one_byte_corruption_reports_the_offset()
    local name = "mixed_keys.lua"
    local body = readFile(GOLDEN .. "/" .. name)
    local offset = 12
    local corrupted = body:sub(1, offset - 1) .. "\0" .. body:sub(offset + 1)

    local ok, err = pcall(goldenMatch, name, corrupted, "probe")
    truthy(not ok, "a corrupted golden must fail")
    local message = tostring(err)
    truthy(message:find(name, 1, true) ~= nil, "the error names the golden")
    truthy(
        message:find("byte " .. offset, 1, true) ~= nil,
        "the error reports the first differing offset (" .. offset .. "): " .. message
    )
end

local function test_two_processes_write_identical_files()
    local one, two = TMP .. "-proc-a.lua", TMP .. "-proc-b.lua"
    local probe = TMP .. "-probe.lua"
    removeIfPresent(one)
    removeIfPresent(two)
    local script = [[
local M = assert(loadfile(arg[1]))()
local shared = { label = "shared" }
local value = { zeta = 1, alpha = shared, beta = shared, list = { 1, 2, 3 } }
value.self = value
local got, err = M.dump_to_file(value, arg[2])
assert(got == arg[2], tostring(err))
]]
    local handle = assert(io.open(probe, "wb"), "cannot write the probe script")
    handle:write(script)
    handle:close()

    local lib = ROOT .. "/client/lua/serialize.lua"
    local ok1, out1 = runShell("luajit " .. shq(probe) .. " " .. shq(lib) .. " " .. shq(one))
    truthy(ok1, "first process wrote its file: " .. tostring(out1))
    local ok2, out2 = runShell("luajit " .. shq(probe) .. " " .. shq(lib) .. " " .. shq(two))
    truthy(ok2, "second process wrote its file: " .. tostring(out2))

    local first, second = readFile(one), readFile(two)
    truthy(#first > 0, "the first file is not empty")
    local same = runShell("cmp -s " .. shq(one) .. " " .. shq(two))
    truthy(same, "two processes produced byte-identical files")
    eq(first, second, "and identical bytes in-process")
    os.remove(one)
    os.remove(two)
    os.remove(probe)
end

return {
    test_dump_to_file_writes_loadable_lua,
    test_dump_to_file_returns_nil_and_err_without_io_open,
    test_dump_to_file_returns_nil_and_err_without_an_io_table,
    test_dump_to_file_refuses_an_unwritable_path,
    test_dump_to_file_refuses_an_empty_path,
    test_the_file_cap_is_larger_than_the_preview_cap,
    test_golden_cycle_is_byte_identical,
    test_golden_mixed_keys_is_byte_identical,
    test_golden_truncated_array_is_byte_identical,
    test_every_golden_parses_as_lua_51,
    test_a_missing_golden_names_the_file,
    test_a_one_byte_corruption_reports_the_offset,
    test_two_processes_write_identical_files,
}
