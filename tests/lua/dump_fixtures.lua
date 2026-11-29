-- tests/lua/dump_fixtures.lua
--
-- Shared fixture values for test_serialize.lua and make_goldens.lua, so the
-- golden files and the assertions can never drift apart.

local F = {}

function F.failure_case()
    local shared = { label = "shared" }
    local deep = { ten = "bottom" }
    for _, level in ipairs({ "nine", "eight", "seven", "six", "five", "four", "three", "two", "one" }) do
        deep = { [level] = deep }
    end
    local fixture = {
        ["$ref"] = "literal reserved key",
        nan = 0 / 0,
        inf = 1 / 0,
        neg = -1 / 0,
        hole = { 1, 2, [4] = 4 },
        flags = { true, false },
        deep = deep,
        first = shared,
        second = shared,
        fn = function(a, b) return a, b end,
    }
    fixture.cycle = fixture
    return fixture
end

function F.shared_sorted()
    local shared = { name = "leaf", n = 1 }
    return {
        zebra = 1,
        alpha = 2,
        [3] = "three",
        [1] = "one",
        left = shared,
        right = shared,
    }
end

return F
