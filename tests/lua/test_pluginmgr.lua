-- tests/lua/test_pluginmgr.lua
--
-- Lifecycle suite for client/lua/pluginmgr.lua. Every case records the OnLoad /
-- OnEnable / OnDisable / OnUnload callbacks AND the notify() messages into one
-- ordered log, so a lifecycle that fires the right callbacks in the wrong order
-- fails here rather than looking correct in isolation.
--
-- The loader seam is the real contract: `load(source, name) -> chunk | nil, err`
-- receives the plugin's SOURCE TEXT and returns a compiled chunk, which is what
-- a native loadstring wrapper in the game environment does.

local ROOT = _G.MWRC_TEST_ROOT or "."
local DIR = _G.MWRC_TEST_DIR or "tests/lua"

local M = assert(loadfile(ROOT .. "/client/lua/pluginmgr.lua"))()

local LIFECYCLE = [[
local plugin = {}
function plugin:OnLoad() log("OnLoad") end
function plugin:OnEnable() log("OnEnable") end
function plugin:OnDisable() log("OnDisable") end
function plugin:OnUnload() log("OnUnload") end
%s
return plugin
]]

local function eq(got, want, what)
    if got ~= want then
        error(string.format("%s: expected %s, got %s", what, tostring(want), tostring(got)), 2)
    end
end

local function truthy(value, what)
    if not value then error(what .. " is falsy", 2) end
end

local function sequence(log, expected, what)
    local got = table.concat(log, ",")
    local want = table.concat(expected, ",")
    if got ~= want then
        error(string.format("%s: expected [%s], got [%s]", what, want, got), 2)
    end
end

local function clear(list)
    for i = #list, 1, -1 do list[i] = nil end
end

-- One fixture: a manager whose loader compiles the source into an environment
-- holding `log`, plus the notify sink. Overrides are appended to the lifecycle
-- source, so redefining one method replaces the base definition.
local function newFixture(overrides)
    local log, notes = {}, {}

    local function compile(source)
        local chunk, err = loadstring(source)
        if not chunk then return nil, err end
        setfenv(chunk, setmetatable({
            log = function(name) log[#log + 1] = name end,
        }, { __index = _G }))
        return chunk
    end

    local manager = M.new({
        load = function(source, _name)
            return compile(source)
        end,
        notify = function(tag, message, level)
            notes[#notes + 1] = { tag = tag, message = message, level = level or "info" }
        end,
    })

    local source = string.format(LIFECYCLE, overrides or "")
    return manager, notes, log, source
end

local function test_load_calls_OnLoad_before_OnEnable()
    local manager, notes, log, source = newFixture()
    truthy(manager:loadPlugin(source, "Ordered"), "load returns true")

    sequence(log, { "OnLoad", "OnEnable" }, "load order")
    eq(#notes, 2, "Loading and Enabling both notify")
    truthy(notes[1].message:find("Loading", 1, true), "first notify announces loading")
    truthy(notes[2].message:find("Enabling", 1, true), "second notify announces enabling")
    eq(manager.plugins.Ordered, true, "plugin is enabled after a load")
    truthy(manager:getPlugin("Ordered") ~= nil, "plugin is registered")
end

local function test_unload_calls_OnDisable_before_OnUnload()
    local manager, notes, log, source = newFixture()
    assert(manager:loadPlugin(source, "Ordered"))
    clear(log)
    clear(notes)

    truthy(manager:unloadPlugin("Ordered"), "unload returns true")

    sequence(log, { "OnDisable", "OnUnload" }, "unload order")
    eq(#notes, 2, "disable and unload both notify")
    truthy(notes[1].message:find("Disabling", 1, true), "first notify disables")
    truthy(notes[2].message:find("Unloading", 1, true), "second notify unloads")
    eq(manager:getPlugin("Ordered"), nil, "plugin is unregistered")
    eq(manager.plugins.Ordered, nil, "enabled flag is cleared")
end

local function test_full_cycle_ordering()
    local manager, _notes, log, source = newFixture()
    assert(manager:loadPlugin(source, "Cycle"))
    truthy(manager:enablePlugin("Cycle"), "re-enabling an enabled plugin is a no-op true")
    assert(manager:disablePlugin("Cycle"))
    assert(manager:enablePlugin("Cycle"))
    assert(manager:unloadPlugin("Cycle"))

    sequence(
        log,
        { "OnLoad", "OnEnable", "OnDisable", "OnEnable", "OnDisable", "OnUnload" },
        "load, disable, re-enable, unload"
    )
end

local function test_reload_runs_the_whole_lifecycle_twice()
    local manager, _notes, log, source = newFixture()
    assert(manager:loadPlugin(source, "Twice"))
    assert(manager:unloadPlugin("Twice"))
    assert(manager:loadPlugin(source, "Twice"))

    sequence(
        log,
        { "OnLoad", "OnEnable", "OnDisable", "OnUnload", "OnLoad", "OnEnable" },
        "two full lifecycles"
    )
end

local function test_failing_OnLoad_registers_nothing()
    local manager, notes, log, source = newFixture(
        [[function plugin:OnLoad() error("boom") end]]
    )
    eq(manager:loadPlugin(source, "Broken"), false, "a throwing OnLoad fails the load")

    eq(log[1], nil, "OnEnable never ran")
    eq(manager:getPlugin("Broken"), nil, "nothing registered")
    eq(manager.plugins.Broken, nil, "not enabled")
    local last = notes[#notes]
    eq(last.level, "error", "the failure is reported at error level")
    truthy(last.message:find("boom", 1, true), "the failure message carries the cause")
end

local function test_failing_OnEnable_rolls_back_through_OnDisable()
    local manager, _notes, log, source = newFixture(
        [[function plugin:OnEnable() error("enable boom") end]]
    )
    eq(manager:loadPlugin(source, "NoEnable"), false, "a throwing OnEnable fails the load")

    sequence(log, { "OnLoad", "OnDisable" }, "rollback runs OnDisable after OnLoad")
    eq(manager:getPlugin("NoEnable"), nil, "plugin is dropped after a failed enable")
    eq(manager.plugins.NoEnable, nil, "not left half-enabled")
end

local function test_failing_OnDisable_still_completes_the_unload()
    local manager, notes, log, source = newFixture(
        [[function plugin:OnDisable() log("OnDisable") error("disable boom") end]]
    )
    assert(manager:loadPlugin(source, "NoDisable"))
    clear(log)
    clear(notes)
    truthy(manager:unloadPlugin("NoDisable"), "unload still returns true")

    sequence(log, { "OnDisable", "OnUnload" }, "unload survives a throwing OnDisable")
    eq(manager:getPlugin("NoDisable"), nil, "plugin is gone")
    local saw_error = false
    for i = 1, #notes do
        if notes[i].level == "error" then saw_error = true end
    end
    truthy(saw_error, "the disable error is reported")
end

local function test_duplicate_load_is_a_noop()
    local manager, _notes, log, source = newFixture()
    assert(manager:loadPlugin(source, "Once"))
    eq(#log, 2, "one lifecycle so far")
    truthy(manager:loadPlugin(source, "Once"), "a second load returns true")
    eq(#log, 2, "the second load ran no lifecycle callback")
end

local function test_missing_loader_and_missing_plugin_do_not_raise()
    local manager = M.new({ notify = function() end })
    eq(manager:loadPlugin("return {}", "NoLoader"), false, "no loader means no load")
    eq(manager:unloadPlugin("Ghost"), false, "unloading an unknown plugin is false")
    eq(manager:enablePlugin("Ghost"), false, "enabling an unknown plugin is false")
    eq(manager:disablePlugin("Ghost"), false, "disabling an unknown plugin is false")
end

local function test_a_chunk_returning_a_non_table_is_reported_not_raised()
    local notes = {}
    local manager = M.new({
        load = function() return function() return 42 end end,
        notify = function(tag, message, level)
            notes[#notes + 1] = { tag = tag, message = message, level = level or "info" }
        end,
    })
    truthy(manager:loadPlugin("ignored", "Scalar"), "a scalar-returning plugin is tolerated")
    local reported = false
    for i = 1, #notes do
        if notes[i].message:find("not table", 1, true) then reported = true end
    end
    truthy(reported, "the returned type is reported")
end

local function test_a_chunk_that_raises_on_load_registers_nothing()
    local notes = {}
    local manager = M.new({
        load = function() return function() error("chunk blew up") end end,
        notify = function(tag, message, level)
            notes[#notes + 1] = { tag = tag, message = message, level = level or "info" }
        end,
    })
    eq(manager:loadPlugin("ignored", "Explodes"), false, "a raising chunk fails the load")
    eq(manager:getPlugin("Explodes"), nil, "nothing registered")
    truthy(
        notes[#notes].message:find("chunk blew up", 1, true),
        "the chunk error is surfaced"
    )
end

local function test_an_uncompilable_source_registers_nothing()
    local manager, notes = M.new({
        load = function(source) return loadstring(source) end,
        notify = function() end,
    }), {}
    eq(manager:loadPlugin("local = = broken", "Uncompilable"), false, "a syntax error fails the load")
    eq(manager:getPlugin("Uncompilable"), nil, "nothing registered")
    eq(notes[1], nil, "no stray notify target")
end

local function test_list_is_sorted_and_reflects_state()
    local manager, _notes, _log, source = newFixture()
    assert(manager:loadPlugin(source, "zeta"))
    assert(manager:loadPlugin(source, "Alpha"))

    local names = manager:list()
    eq(names[1], "Alpha", "sorted first")
    eq(names[2], "zeta", "sorted second")
    eq(#names, 2, "both plugins listed")
end

return {
    test_load_calls_OnLoad_before_OnEnable,
    test_unload_calls_OnDisable_before_OnUnload,
    test_full_cycle_ordering,
    test_reload_runs_the_whole_lifecycle_twice,
    test_failing_OnLoad_registers_nothing,
    test_failing_OnEnable_rolls_back_through_OnDisable,
    test_failing_OnDisable_still_completes_the_unload,
    test_duplicate_load_is_a_noop,
    test_missing_loader_and_missing_plugin_do_not_raise,
    test_a_chunk_returning_a_non_table_is_reported_not_raised,
    test_a_chunk_that_raises_on_load_registers_nothing,
    test_an_uncompilable_source_registers_nothing,
    test_list_is_sorted_and_reflects_state,
}
