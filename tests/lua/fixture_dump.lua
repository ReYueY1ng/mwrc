-- tests/lua/fixture_dump.lua
--
-- Cross-process determinism fixture: prints one serializer dump to stdout.
--   luajit tests/lua/fixture_dump.lua client/lua/serialize.lua
-- Two invocations must print identical bytes (see test_serialize.lua).

local serializePath = arg and arg[1] or "client/lua/serialize.lua"
local M = assert(loadfile(serializePath))()

local shared = { kind = "shared", n = 1 }
local function own(a, b) return a + b end

local meta_ud = newproxy(true)
getmetatable(meta_ud).tag = "meta"

local fixture = {
    title = "fixture",
    nums = { 3, 1, 2 },
    flags = { yes = true, no = false },
    nan = 0 / 0,
    inf = 1 / 0,
    neginf = -1 / 0,
    text = "quote\" and\nnewline",
    userdata = newproxy(false),
    meta_userdata = meta_ud,
    thread = coroutine.create(function() end),
    fn = own,
    first = shared,
    second = shared,
    mixed = { [10] = "ten", [2] = "two", zed = "z", alpha = "a" },
    ["$meta"] = "reserved",
    ["$ref"] = "reserved",
}
fixture.self = fixture
fixture.first.owner = fixture

io.write(M.dump(fixture))
