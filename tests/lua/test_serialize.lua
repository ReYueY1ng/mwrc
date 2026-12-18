-- tests/lua/test_serialize.lua
--
-- Suite for client/lua/serialize.lua, one `local function test_<name>` per case,
-- returned in declaration order. Goldens under tests/lua/golden/ hold the
-- serializer's own bytes; the compare is a byte-for-byte diff that names the
-- file and the first differing offset.

local ROOT = _G.MWRC_TEST_ROOT or "."
local DIR = _G.MWRC_TEST_DIR or "tests/lua"
local GOLDEN = DIR .. "/golden"

local M = assert(loadfile(ROOT .. "/client/lua/serialize.lua"))()
local F = assert(loadfile(DIR .. "/dump_fixtures.lua"))()

local function eq(got, want, what)
    if got ~= want then
        error(string.format("%s: expected %s, got %s", what, tostring(want), tostring(got)), 2)
    end
end

local function truthy(v, what)
    if not v then error(what .. " is falsy", 2) end
end

local function contains(hay, needle, what)
    if not hay:find(needle, 1, true) then
        error(string.format("%s: %q not found in output", what, needle), 2)
    end
end

local function absent(hay, needle, what)
    if hay:find(needle, 1, true) then
        error(string.format("%s: %q must not appear in output", what, needle), 2)
    end
end

local function noAddress(text, what)
    local _, n = text:gsub("0x%x+", "")
    if n ~= 0 then
        error(string.format("%s: output still carries %d 0x address(es)", what, n), 2)
    end
end

local function countOf(hay, needle)
    local n, pos = 0, 1
    while true do
        local a, b = hay:find(needle, pos, true)
        if not a then return n end
        n = n + 1
        pos = b + 1
    end
end

local function readFile(path)
    local f = io.open(path, "rb")
    if not f then error("cannot read " .. path, 2) end
    local data = f:read("*a")
    f:close()
    return data
end

local function goldenCompare(name, actual, what)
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
        what, name, path, offset, #expected, #actual), 2)
end

local function runShell(cmd)
    local pipe = io.popen(cmd)
    if not pipe then return false, "io.popen unavailable" end
    local out = pipe:read("*a") or ""
    local ok = pipe:close()
    return ok, out
end

local function shq(s)
    return string.format("%q", s)
end

local function test_serialize_numbers()
    eq(M.dump(0 / 0), "return 0/0\n", "nan")
    eq(M.dump(1 / 0), "return 1/0\n", "inf")
    eq(M.dump(-1 / 0), "return -1/0\n", "negative inf")
    eq(M.dump(42), "return 42\n", "integer")
    eq(M.dump(1.5), "return 1.5\n", "float")
    eq(M.dump(-3), "return -3\n", "negative integer")
end

local function test_serialize_string_escapes()
    eq(M.dump("a\nb\t\"c\"\\d"), 'return "a\\nb\\t\\"c\\"\\\\d"\n', "escapes")
    eq(M.dump("nul\0byte"), 'return "nul\\000byte"\n', "nul byte")
end

local function test_serialize_key_order_strings_numbers_others()
    local t = {
        ["zeta"] = 1,
        [true] = "bool",
        [10] = "ten",
        [2] = "two",
        zebra = "z",
        alpha = "a",
        [function() end] = "fn",
    }
    local out = M.dump(t)
    local iAlpha = assert(out:find('["alpha"]', 1, true), "alpha key")
    local iZebra = assert(out:find('["zebra"]', 1, true), "zebra key")
    local iZeta = assert(out:find('["zeta"]', 1, true), "zeta key")
    local iTwo = assert(out:find("[2] =", 1, true), "number key 2")
    local iTen = assert(out:find("[10] =", 1, true), "number key 10")
    truthy(iAlpha < iZebra and iZebra < iZeta, "strings sort lexically")
    truthy(iZeta < iTwo, "strings before numbers")
    truthy(iTwo < iTen, "numbers sort ascending")
    local iOther = assert(out:find("[function() end] =", 1, true), "function key literal")
    truthy(iTen < iOther, "numbers before other key types")
    contains(out, '= "bool",', "boolean-keyed value present")
    truthy(out:find("[true] =", 1, true) ~= nil, "boolean key literal")
end

local function test_serialize_reserved_key_escaped()
    local out = M.dump({ ["$ref"] = 1, ["$userdata"] = 2, ["$truncated"] = 3, ["$meta"] = 4, ["$tolua"] = 5 })
    contains(out, '["$$ref"]', "reserved $ref escaped")
    contains(out, '["$$userdata"]', "reserved $userdata escaped")
    contains(out, '["$$truncated"]', "reserved $truncated escaped")
    contains(out, '["$$meta"]', "reserved $meta escaped")
    contains(out, '["$$tolua"]', "reserved $tolua escaped")
    absent(out, '["$ref"]', "structural $ref")
    absent(out, '["$meta"]', "structural $meta")
    absent(out, '["$tolua"]', "structural $tolua")
end

local function test_serialize_cycle_uses_ref_array()
    local t = { name = "root", list = { 1, 2 } }
    t.self = t
    t.list.owner = t
    local out = M.dump(t)
    eq(countOf(out, '{ ["$ref"] = {} }'), 2, "both back-references point at the root path")
    contains(out, '["self"] = { ["$ref"] = {} }', "cycle to root is an empty path array")
    contains(out, '["owner"] = { ["$ref"] = {} }', "nested cycle to root is an empty path array")
    local child = { leaf = true }
    local two = { a = { b = child }, c = child }
    contains(M.dump(two), '{ ["$ref"] = {"a", "b"} }', "shared child referenced by its full path")
    noAddress(out, "cycle")
end

local function test_serialize_shared_table_emitted_once()
    local shared = { id = 7 }
    local out = M.dump({ a = shared, b = shared, c = { shared } })
    eq(countOf(out, '["id"] = 7'), 1, "shared table literal emitted once")
    eq(countOf(out, '{ ["$ref"] = {"a"} }'), 2, "both later references point at the first path")
end

local function test_serialize_userdata_placeholder()
    local out = M.dump({ ud = newproxy(false), co = coroutine.create(function() end) })
    contains(out, '["$userdata"] = "userdata: #2"', "userdata placeholder, second address id")
    contains(out, '["$userdata"] = "thread: #1"', "thread placeholder, first address id")
    noAddress(out, "userdata")
end

local function test_serialize_userdata_metatable()
    local ud = newproxy(true)
    local mt = getmetatable(ud)
    mt.kind = "probe"
    mt.__index = function() return nil end
    local out = M.dump({ obj = ud })
    contains(out, '["$userdata"] = "userdata: #1"', "userdata placeholder")
    contains(out, '["$meta"] = {', "metatable emitted")
    contains(out, '["kind"] = "probe"', "metatable field")
    contains(out, '["__index"] = function(', "metatable metamethod")
    local restored = assert(M.load_dump(out))
    eq(restored.obj["$meta"].kind, "probe", "$meta survives a round trip")
end

local function test_serialize_protected_userdata_metatable()
    local ud = newproxy(true)
    local mt = getmetatable(ud)
    mt.kind = "protected"
    mt.__metatable = "locked"
    eq(getmetatable(ud), "locked", "getmetatable is protected")
    local out = M.dump(ud)
    contains(out, '["kind"] = "protected"', "debug.getmetatable bypasses __metatable")
end

local function test_serialize_shared_userdata_metatable()
    local mt = { kind = "shared" }
    local a, b = newproxy(true), newproxy(true)
    debug.setmetatable(a, mt)
    debug.setmetatable(b, mt)
    local out = M.dump({ a = a, b = b })
    eq(countOf(out, '["$meta"] = {\n'), 1, "metatable literal emitted once")
    contains(out, '["$meta"] = { ["$ref"] = {"a", "$meta"} }', "second userdata references the first metatable")
    local restored = assert(M.load_dump(out))
    truthy(restored.a["$meta"] == restored.b["$meta"], "shared metatable stays shared")
end

local function test_serialize_userdata_meta_can_be_disabled()
    local ud = newproxy(true)
    getmetatable(ud).kind = "probe"
    absent(M.dump(ud, { meta = false }), "$meta", "meta=false")
end

local function test_serialize_table_metatable()
    local mt = { kind = "table-meta", __index = function() return nil end }
    local t = setmetatable({ field = 1 }, mt)
    local out = M.dump(t)
    contains(out, '["$meta"] = {', "table metatable emitted")
    contains(out, '["kind"] = "table-meta"', "table metatable field")
    contains(out, '["field"] = 1', "table field")
    local restored = assert(M.load_dump(out))
    eq(restored["$meta"].kind, "table-meta", "$meta on a table survives a round trip")
    eq(restored.field, 1, "table field survives a round trip")
end

local function test_serialize_protected_table_metatable()
    local mt = { kind = "protected-table" }
    mt.__metatable = "locked"
    local t = setmetatable({ field = 2 }, mt)
    eq(getmetatable(t), "locked", "getmetatable is protected")
    local out = M.dump(t)
    contains(out, '["kind"] = "protected-table"', "debug.getmetatable bypasses table __metatable")
end

local function test_serialize_shared_table_metatable()
    local mt = { kind = "shared-table" }
    local a = setmetatable({ id = 1 }, mt)
    local b = setmetatable({ id = 2 }, mt)
    local out = M.dump({ a = a, b = b })
    eq(countOf(out, '["$meta"] = {\n'), 1, "table metatable literal emitted once")
    contains(out, '["$meta"] = { ["$ref"] = {"a", "$meta"} }', "second table references the first metatable")
    local restored = assert(M.load_dump(out))
    truthy(restored.a["$meta"] == restored.b["$meta"], "shared table metatable stays shared")
end

local function test_serialize_table_meta_can_be_disabled()
    local t = setmetatable({ field = 3 }, { kind = "off" })
    absent(M.dump(t, { meta = false }), "$meta", "meta=false for tables")
end

local function test_serialize_tolua_type_is_recorded()
    local saved = _G.tolua
    _G.tolua = { type = function(v)
        if type(v) == "userdata" then return "FakeActor" end
        return type(v)
    end }
    local out = M.dump({ obj = newproxy(true) })
    _G.tolua = saved
    contains(out, '["$tolua"] = "FakeActor"', "tolua.type name")
    local restored = assert(M.load_dump(out))
    eq(restored.obj["$tolua"], "FakeActor", "$tolua survives a round trip")
end

local function test_serialize_tolua_type_absent_or_invalid()
    local saved = _G.tolua
    _G.tolua = { type = function() error("boom") end }
    local threw = M.dump(newproxy(true))
    _G.tolua = { type = function() return "userdata" end }
    local plain = M.dump(newproxy(true))
    _G.tolua = saved
    absent(threw, "$tolua", "a throwing tolua.type is ignored")
    absent(plain, "$tolua", "a plain Lua type name is ignored")
end

local function test_serialize_tolua_type_without_meta()
    local saved = _G.tolua
    _G.tolua = { type = function() return "FakeActor" end }
    local out = M.dump(newproxy(true), { meta = false })
    _G.tolua = saved
    eq(out, 'return { ["$userdata"] = "userdata: #1", ["$tolua"] = "FakeActor" }\n', "compact userdata literal")
end

local function test_serialize_tolua_table_type()
    local saved = _G.tolua
    local tolua_table = { field = 1 }
    _G.tolua = { type = function(v)
        if v == tolua_table then return "FakeTableClass" end
        return type(v)
    end }
    local out = M.dump({ obj = tolua_table })
    _G.tolua = saved
    eq(countOf(out, '["$tolua"] = "FakeTableClass"'), 1, "one tolua table class")
    contains(out, '["field"] = 1', "table field still dumped")
    local restored = assert(M.load_dump(out))
    eq(restored.obj["$tolua"], "FakeTableClass", "$tolua on a table survives a round trip")
    eq(restored.obj.field, 1, "table field survives a round trip")
end

local function test_serialize_tolua_ubox_is_summarised()
    local ubox = {
        [newproxy(false)] = "first",
        [newproxy(false)] = "second",
    }
    local mt = {
        tolua_ubox = ubox,
        __index = function() return nil end,
        [".get"] = { name = function() end },
    }
    local ud = newproxy(true)
    debug.setmetatable(ud, mt)
    local out = M.dump(ud)
    contains(out, '["tolua_ubox"] = { ["$tolua"] = { entries = 2 } }', "ubox summarised by entry count")
    contains(out, '["name"] = function() end', "tolua getter table is still dumped")
    absent(out, "first", "ubox values are not walked")
    noAddress(out, "tolua")
    truthy(loadstring(out) ~= nil, "tolua output loads")
end

local function test_serialize_depth_cap_truncated()
    local out = M.dump({ a = { b = { c = { d = 1 } } } }, { max_depth = 1 })
    contains(out, '{ ["$truncated"] = true }', "depth cap marker")
    absent(out, "d = 1", "values below the cap")
end

local function test_serialize_function_signature()
    eq(M.dump(function(a, b) return a end), "return function(a, b) end\n", "named params")
    eq(M.dump(function(...) return ... end), "return function(...) end\n", "vararg")
end

local function test_serialize_array_10k_truncated_under_byte_cap()
    local big = {}
    for i = 1, 10000 do big[i] = i end
    local out = M.dump(big, { max_items = 200 })
    truthy(#out <= 65536, "output respects the default 64 KiB cap")
    contains(out, "truncated", "truncation notice")
    contains(out, "of 10000 items", "truncation counts the real size")
    contains(out, "[200] = 200,", "the 200th item is present")
    absent(out, "[201]", "items past the cap are absent")
    truthy(loadstring(out) ~= nil, "truncated output still parses")
end

local function test_serialize_byte_cap_truncates()
    local big = {}
    for i = 1, 500 do big["k" .. i] = string.rep("x", 40) end
    local out = M.dump(big, { max_bytes = 4096 })
    truthy(#out <= 4096, "custom byte cap respected")
    contains(out, "truncated", "byte-cap truncation notice")
    truthy(loadstring(out) ~= nil, "byte-capped output still parses")
end

local function test_serialize_zero_caps_stay_loadable()
    local zero_bytes = M.dump({ a = 1 }, { max_bytes = 0 })
    contains(zero_bytes, "truncated", "byte-cap notice")
    truthy(loadstring(zero_bytes) ~= nil, "max_bytes=0 output still parses")
    local zero_items = M.dump({ a = 1, b = 2 }, { max_items = 0 })
    contains(zero_items, "of 2 items", "root item count is reported")
    truthy(loadstring(zero_items) ~= nil, "max_items=0 output still parses")
end

local function test_serialize_deep_chain_never_overflows()
    local root, cursor = {}, nil
    cursor = root
    for _ = 1, 400 do
        cursor.next = {}
        cursor = cursor.next
    end
    local out = M.dump(root)
    contains(out, '{ ["$truncated"] = true }', "depth cap reached")
    truthy(#out < 65536, "a 400-deep chain stays inside the byte cap")
    truthy(loadstring(out) ~= nil, "truncated output still parses")
end

local function test_serialize_no_forbidden_markers()
    local out = M.dump(F.failure_case())
    for _, marker in ipairs({
        "@service", "@mtype", "@rtype", "@builtin", "---@meta", "getupvalue",
    }) do
        absent(out, marker, "forbidden marker " .. marker)
    end
end

local function test_serialize_indent_mode_has_no_return()
    local out = M.dump({ a = 1 }, { mode = "indent" })
    eq(out, '{\n    ["a"] = 1,\n}\n', "indent mode body")
    truthy(out:sub(1, 7) ~= "return ", "no return prefix")
end

local function test_serialize_sort_false_still_loadable()
    local out = M.dump({ b = 2, a = 1, c = { 3 } }, { sort = false })
    local chunk = assert(loadstring(out), "sort=false output must load")
    local restored = chunk()
    eq(restored.a, 1, "a")
    eq(restored.c[1], 3, "c[1]")
end

local function test_serialize_output_loads_back()
    local value = { s = "text", n = 3, list = { 1, 2, 3 }, nested = { flag = true } }
    local restored = assert(loadstring(M.dump(value)))()
    eq(restored.s, "text", "string field")
    eq(restored.n, 3, "number field")
    eq(#restored.list, 3, "array length")
    eq(restored.nested.flag, true, "boolean field")
end

local function test_serialize_golden_failure_scenario()
    local out = M.dump(F.failure_case())
    goldenCompare("failure_case.lua", out, "failure scenario")
    noAddress(out, "failure scenario")
    eq(countOf(out, "0x"), 0, "no 0x address in the golden text")
end

local function test_serialize_golden_shared_and_sorted()
    goldenCompare("shared_sorted.lua", M.dump(F.shared_sorted()), "shared/sorted golden")
end

local function test_serialize_determinism_across_processes()
    local one, two = "/tmp/mwrc-determinism-a.lua", "/tmp/mwrc-determinism-b.lua"
    os.remove(one)
    os.remove(two)
    local fixture = shq(ROOT .. "/tests/lua/fixture_dump.lua")
    local lib = shq(ROOT .. "/client/lua/serialize.lua")
    local ok1, out1 = runShell("luajit " .. fixture .. " " .. lib .. " > " .. shq(one))
    truthy(ok1, "first serializer process: " .. tostring(out1))
    local ok2, out2 = runShell("luajit " .. fixture .. " " .. lib .. " > " .. shq(two))
    truthy(ok2, "second serializer process: " .. tostring(out2))
    local first, second = readFile(one), readFile(two)
    truthy(#first > 0, "first process emitted output")
    if first ~= second then
        error(string.format("two processes differ: %d vs %d bytes", #first, #second), 2)
    end
    local same = runShell("cmp -s " .. shq(one) .. " " .. shq(two))
    truthy(same, "cmp reports identical bytes")
    os.remove(one)
    os.remove(two)
end

local function test_serialize_dump_to_file_writes_loadable_lua()
    local path = "/tmp/mwrc-dump-to-file.lua"
    os.remove(path)
    local value = { name = "written", list = { 1, 2 }, nested = { k = "v" } }
    local got, err = M.dump_to_file(value, path)
    eq(got, path, "returned path")
    eq(err, nil, "no error")
    local ok = runShell("luac5.1 -p " .. shq(path))
    truthy(ok, "luac5.1 accepts the dumped file")
    local restored = assert(loadfile(path))()
    eq(restored.name, "written", "round-tripped field")
    os.remove(path)
end

local function test_serialize_dump_to_file_without_io_returns_error()
    local saved = _G.io
    _G.io = {}
    local path, err = M.dump_to_file({ a = 1 }, "/tmp/mwrc-no-io.lua")
    _G.io = saved
    eq(path, nil, "no path with a stubbed io table")
    truthy(type(err) == "string" and err ~= "", "error string returned")
    contains(err, "io.open", "error names the missing primitive")
end

local function test_serialize_dump_to_file_missing_io_table_returns_error()
    local saved = _G.io
    _G.io = nil
    local path, err = M.dump_to_file({ a = 1 }, "/tmp/mwrc-no-io2.lua")
    _G.io = saved
    eq(path, nil, "no path without an io table")
    truthy(type(err) == "string", "error string returned")
end

local function test_serialize_dump_to_file_rejects_bad_path()
    local path, err = M.dump_to_file({ a = 1 }, "")
    eq(path, nil, "empty path refused")
    contains(err, "path", "error names the argument")
end

local function test_serialize_metamethod_hostile_table_is_dumped()
    local t = setmetatable({ real = 1 }, {
        __pairs = function() error("__pairs must not be consulted") end,
        __index = function() error("__index must not be consulted") end,
        __tostring = function() error("__tostring must not be consulted") end,
    })
    local ok, out = pcall(M.dump, t)
    truthy(ok, "dump survives throwing metamethods")
    contains(out, '["real"] = 1', "raw pair present")
    contains(out, '["$meta"] = {', "metatable is dumped")
    contains(out, '["__pairs"] = function(', "metatable metamethod dumped without calling it")
    absent(out, "must not be consulted", "hostile metamethod body never ran")
end

local function test_serialize_other_keys_stable_across_runs()
    local one, two = {}, {}
    one.key = 1
    two.key = 2
    local a = M.dump({ [one] = "first", [two] = "second" })
    local b = M.dump({ [two] = "second", [one] = "first" })
    eq(a, b, "insertion order does not leak into non-string key order")
    contains(a, '["key"] = 1', "first other key rendered as a table literal")
    contains(a, '["key"] = 2', "second other key rendered as a table literal")
    local nested = { alpha = "a" }
    local c = M.dump({ [one] = nested, [two] = nested })
    contains(c, '{ ["$ref"] = {"#k1"} }', "path under a non-string key uses #k segments")
end


local function test_serialize_load_dump_round_trips()
    local back = assert(M.load_dump(M.dump({ a = 1, arr = { 2, 3 }, text = "x" }, { mode = "indent" })))
    eq(back.a, 1, "number survives")
    eq(back.arr[2], 3, "array survives")
    eq(back.text, "x", "string survives")
end

local function test_serialize_load_dump_restores_a_cycle()
    local value = { name = "root" }
    value.self = value
    local back = assert(M.load_dump(M.dump(value, { mode = "indent" })))
    truthy(back.self == back, "the $ref resolves to the same table, not a copy")
end

local function test_serialize_load_dump_keeps_shared_subtables_shared()
    local shared = { k = 1 }
    local back = assert(M.load_dump(M.dump({ left = shared, right = shared }, { mode = "indent" })))
    truthy(back.left == back.right, "a $ref that names a sibling must share the object")
end

local function test_serialize_load_dump_rejects_junk()
    local value, err = M.load_dump("this is not lua")
    truthy(value == nil, "junk yields nil")
    truthy(type(err) == "string", "junk yields an error string")
    local no_value, no_err = M.load_dump(nil)
    truthy(no_value == nil and type(no_err) == "string", "a non-string yields an error")
end

return {
    test_serialize_numbers,
    test_serialize_string_escapes,
    test_serialize_key_order_strings_numbers_others,
    test_serialize_reserved_key_escaped,
    test_serialize_cycle_uses_ref_array,
    test_serialize_shared_table_emitted_once,
    test_serialize_userdata_placeholder,
    test_serialize_userdata_metatable,
    test_serialize_protected_userdata_metatable,
    test_serialize_shared_userdata_metatable,
    test_serialize_userdata_meta_can_be_disabled,
    test_serialize_table_metatable,
    test_serialize_protected_table_metatable,
    test_serialize_shared_table_metatable,
    test_serialize_table_meta_can_be_disabled,
    test_serialize_tolua_type_is_recorded,
    test_serialize_tolua_type_absent_or_invalid,
    test_serialize_tolua_type_without_meta,
    test_serialize_tolua_table_type,
    test_serialize_tolua_ubox_is_summarised,
    test_serialize_depth_cap_truncated,
    test_serialize_function_signature,
    test_serialize_array_10k_truncated_under_byte_cap,
    test_serialize_byte_cap_truncates,
    test_serialize_zero_caps_stay_loadable,
    test_serialize_deep_chain_never_overflows,
    test_serialize_no_forbidden_markers,
    test_serialize_indent_mode_has_no_return,
    test_serialize_sort_false_still_loadable,
    test_serialize_output_loads_back,
    test_serialize_golden_failure_scenario,
    test_serialize_golden_shared_and_sorted,
    test_serialize_determinism_across_processes,
    test_serialize_dump_to_file_writes_loadable_lua,
    test_serialize_dump_to_file_without_io_returns_error,
    test_serialize_dump_to_file_missing_io_table_returns_error,
    test_serialize_dump_to_file_rejects_bad_path,
    test_serialize_metamethod_hostile_table_is_dumped,
    test_serialize_other_keys_stable_across_runs,
    test_serialize_load_dump_round_trips,
    test_serialize_load_dump_restores_a_cycle,
    test_serialize_load_dump_keeps_shared_subtables_shared,
    test_serialize_load_dump_rejects_junk,
}
