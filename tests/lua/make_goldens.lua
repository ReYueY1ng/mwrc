-- tests/lua/make_goldens.lua
--
-- Regenerates tests/lua/golden/*.lua from the serializer itself.
--   luajit tests/lua/make_goldens.lua
-- The files are the serializer's raw bytes, so test_serialize.lua can compare
-- with a plain byte-for-byte diff.

local ROOT = _G.MWRC_TEST_ROOT or "."
local DIR = _G.MWRC_TEST_DIR or "tests/lua"
local GOLDEN = DIR .. "/golden"

local M = assert(loadfile(ROOT .. "/client/lua/serialize.lua"))()
local F = assert(loadfile(DIR .. "/dump_fixtures.lua"))()

local function mkdir(path)
    os.execute("mkdir -p " .. string.format("%q", path))
end

mkdir(GOLDEN)

local function write(name, text)
    local path = GOLDEN .. "/" .. name
    local f = assert(io.open(path, "wb"), "cannot write " .. path)
    f:write(text)
    f:close()
    print("wrote " .. path)
end

write("failure_case.lua", M.dump(F.failure_case()))
write("shared_sorted.lua", M.dump(F.shared_sorted()))
