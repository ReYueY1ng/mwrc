-- tests/lua/test_events.lua
--
-- Suite for client/lua/events.lua: subscribe/unsubscribe through an opaque
-- handle, dispatch, error isolation, remove-during-dispatch, and the growth
-- guarantee the handle indirection exists for - 1000 subscribe/unsubscribe
-- cycles must leave the registry exactly at its baseline, so a long-lived game
-- session cannot leak a slot per frame.
--
-- "Opaque" is asserted, not assumed: a handle is a table whose only stable use
-- is being handed back to removeEvent, and removeEvent accepts it without the
-- caller naming the event.

local ROOT = _G.MWRC_TEST_ROOT or "."
local DIR = _G.MWRC_TEST_DIR or "tests/lua"

local M = assert(loadfile(ROOT .. "/client/lua/events.lua"))()

local function eq(got, want, what)
    if got ~= want then
        error(string.format("%s: expected %s, got %s", what, tostring(want), tostring(got)), 2)
    end
end

local function truthy(value, what)
    if not value then error(what .. " is falsy", 2) end
end

local function falsy(value, what)
    if value then error(what .. " must be falsy, got " .. tostring(value), 2) end
end

local function sortedKeys(t)
    local keys = {}
    for k in next, t do keys[#keys + 1] = tostring(k) end
    table.sort(keys)
    return table.concat(keys, ",")
end

local function test_add_returns_a_handle_and_counts_one()
    local mgr = M.new()
    local handle = mgr:addEvent("chat", function() end)
    eq(type(handle), "table", "handle is a table")
    eq(mgr:count("chat"), 1, "one subscriber")
    eq(mgr:count(), 1, "one live subscription overall")
end

local function test_remove_by_handle_without_naming_the_event()
    local mgr = M.new()
    local handle = mgr:addEvent("chat", function() end)
    truthy(mgr:removeEvent(nil, handle), "removeEvent accepts (nil, handle)")
    eq(mgr:count("chat"), 0, "subscription is gone")
    eq(mgr:count(), 0, "no live subscriptions")
    falsy(mgr:removeEvent(nil, handle), "removing twice is false")
end

local function test_remove_by_event_and_handle()
    local mgr = M.new()
    local handle = mgr:addEvent("chat", function() end)
    truthy(mgr:removeEvent("chat", handle), "removeEvent accepts (event, handle)")
    falsy(mgr:removeEvent("other", handle), "a mismatched event name is refused")
end

local function test_a_foreign_handle_is_refused()
    local one, two = M.new(), M.new()
    local handle = one:addEvent("chat", function() end)
    falsy(two:removeEvent(nil, handle), "another registry cannot remove this handle")
    eq(one:count("chat"), 1, "the owner still has it")
    falsy(one:removeEvent(nil, {}), "a plain table is not a handle")
    falsy(one:removeEvent(nil, nil), "nil is not a handle")
end

local function test_trigger_calls_every_subscriber_in_order()
    local mgr = M.new()
    local order = {}
    mgr:addEvent("chat", function(message) order[#order + 1] = "a:" .. message end)
    mgr:addEvent("chat", function(message) order[#order + 1] = "b:" .. message end)
    mgr:addEvent("other", function() order[#order + 1] = "never" end)

    local called = mgr:triggerEvent("chat", "hi")
    eq(called, 2, "two handlers ran")
    eq(table.concat(order, " "), "a:hi b:hi", "declaration order is dispatch order")
end

local function test_trigger_on_an_unknown_event_is_zero()
    local mgr = M.new()
    eq(mgr:triggerEvent("nobody-listens"), 0, "no handlers means zero")
    mgr:preCheck("idle")
    eq(mgr:count("idle"), 0, "preCheck registers no handler")
    eq(mgr:triggerEvent("idle"), 0, "preCheck alone dispatches nothing")
end

local function test_one_throwing_handler_does_not_stop_the_next()
    local mgr = M.new()
    local ran = 0
    mgr:addEvent("chat", function() error("first blows up") end)
    mgr:addEvent("chat", function() ran = ran + 1 end)

    local called, err = mgr:triggerEvent("chat")
    eq(called, 2, "both handlers were attempted")
    eq(ran, 1, "the healthy handler still ran")
    truthy(type(err) == "string", "the first error is returned")
    truthy(err:find("first blows up", 1, true), "the returned error is the first one raised")
end

local function test_removing_during_dispatch_skips_that_handler_and_nothing_else()
    local mgr = M.new()
    local seen = {}
    local second
    mgr:addEvent("chat", function()
        seen[#seen + 1] = "first"
        mgr:removeEvent(nil, second)
    end)
    second = mgr:addEvent("chat", function() seen[#seen + 1] = "second" end)
    mgr:addEvent("chat", function() seen[#seen + 1] = "third" end)

    mgr:triggerEvent("chat")
    eq(
        table.concat(seen, ","),
        "first,third",
        "the removed handler is skipped and the following one still runs"
    )
    eq(mgr:count("chat"), 2, "the removal took effect")
end

local function test_adding_during_dispatch_waits_for_the_next_trigger()
    local mgr = M.new()
    local seen = {}
    mgr:addEvent("chat", function()
        seen[#seen + 1] = "first"
        mgr:addEvent("chat", function() seen[#seen + 1] = "late" end)
    end)

    mgr:triggerEvent("chat")
    eq(table.concat(seen, ","), "first", "the new handler did not run in this dispatch")
    mgr:triggerEvent("chat")
    eq(table.concat(seen, ","), "first,first,late", "it runs on the next one")
end

local function test_handles_are_distinct_for_the_same_event()
    local mgr = M.new()
    local a = mgr:addEvent("chat", function() end)
    local b = mgr:addEvent("chat", function() end)
    truthy(a ~= b, "each subscription gets its own handle")
    truthy(mgr:removeEvent(nil, a), "the first removes")
    eq(mgr:count("chat"), 1, "one remains")
    truthy(mgr:removeEvent(nil, b), "the second removes")
    eq(mgr:count("chat"), 0, "none remain")
end

local function test_a_handle_does_not_expose_the_callback()
    local mgr = M.new()
    local handle = mgr:addEvent("chat", function() end)
    local keys = sortedKeys(handle)
    truthy(keys:find("event", 1, true) ~= nil, "handle carries its event name")
    falsy(keys:find("func", 1, true), "handle never carries the callback")
    eq(handle.event, "chat", "the event name is readable")
end

local function test_1000_cycles_leave_no_slot_behind()
    local mgr = M.new()
    local baseline_all = mgr:count()
    local baseline_event = mgr:count("cycle")
    local scratch = mgr:addEvent("cycle", function() end)
    mgr:removeEvent(nil, scratch)
    local settled_all = mgr:count()
    local settled_event = mgr:count("cycle")
    eq(settled_all, baseline_all, "a single cycle returns to the baseline")
    eq(settled_event, baseline_event, "the event bucket returns to the baseline")

    for i = 1, 1000 do
        local handle = mgr:addEvent("cycle", function() end)
        mgr:removeEvent(nil, handle)
    end

    eq(mgr:count(), settled_all, "1000 cycles leave the live count at the baseline")
    eq(mgr:count("cycle"), settled_event, "1000 cycles leave the bucket empty")
    eq(sortedKeys(mgr.events), "cycle", "no second event bucket appeared")
    eq(#mgr.events.cycle, 0, "the bucket holds no slot id")
end

local function test_1000_cycles_across_many_events_leave_no_slot_table()
    local mgr = M.new()
    local events = { "chat", "print", "init", "ListPlugins" }
    for round = 1, 250 do
        for i = 1, #events do
            local handle = mgr:addEvent(events[i], function() end)
            mgr:removeEvent(nil, handle)
        end
    end
    eq(mgr:count(), 0, "no live subscription after 1000 cycles over four events")
    local leftover = 0
    for _ in next, mgr.slots do leftover = leftover + 1 end
    eq(leftover, 0, "the slot table holds no dead entry")
    eq(#mgr.events.chat, 0, "chat bucket empty")
    eq(#mgr.events.print, 0, "print bucket empty")
end

local function test_unsubscribing_a_stranger_leaves_the_registry_intact()
    local mgr = M.new()
    local handle = mgr:addEvent("chat", function() end)
    for _ = 1, 100 do
        mgr:removeEvent(nil, { event = "chat", slot = handle.slot + 1 })
    end
    eq(mgr:count("chat"), 1, "a hundred bogus removes changed nothing")
    truthy(mgr:removeEvent(nil, handle), "the real handle still removes")
end

local function test_add_requires_a_function()
    local mgr = M.new()
    local ok, err = pcall(mgr.addEvent, mgr, "chat", "not a function")
    falsy(ok, "addEvent rejects a non-function")
    truthy(type(err) == "string", "it raises with a message")
end

return {
    test_add_returns_a_handle_and_counts_one,
    test_remove_by_handle_without_naming_the_event,
    test_remove_by_event_and_handle,
    test_a_foreign_handle_is_refused,
    test_trigger_calls_every_subscriber_in_order,
    test_trigger_on_an_unknown_event_is_zero,
    test_one_throwing_handler_does_not_stop_the_next,
    test_removing_during_dispatch_skips_that_handler_and_nothing_else,
    test_adding_during_dispatch_waits_for_the_next_trigger,
    test_handles_are_distinct_for_the_same_event,
    test_a_handle_does_not_expose_the_callback,
    test_1000_cycles_leave_no_slot_behind,
    test_1000_cycles_across_many_events_leave_no_slot_table,
    test_unsubscribing_a_stranger_leaves_the_registry_intact,
    test_add_requires_a_function,
}
