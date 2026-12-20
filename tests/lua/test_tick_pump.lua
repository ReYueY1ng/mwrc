-- tests/lua/test_tick_pump.lua
--
-- The game's libwebsockets service drains at most 4 KiB per LuaWebSockettick.
-- Main.lua pumps extra ticks from the threadpool frame callback so a large
-- LoadPlugin frame arrives in a few frames instead of seconds.

local ROOT = _G.MWRC_TEST_ROOT or "."
local DIR = _G.MWRC_TEST_DIR or "tests/lua"

local F = assert(loadfile(DIR .. "/fake_env.lua"))()
local B = assert(loadfile(ROOT .. "/client/MWRCClient.lua"))

local HELLO_OK = '{"protocol":1,"type":"hello_ok","data":{"protocol":1}}'

local function eq(got, want, what)
    if got ~= want then
        error(string.format("%s: expected %s, got %s", what, tostring(want), tostring(got)), 2)
    end
end

local function truthy(value, what)
    if not value then error(what .. " is falsy", 2) end
end

local function boot()
    local game = F.install()
    local state = { ticks = 0 }
    game.websocket.LuaWebSockettick = function()
        state.ticks = state.ticks + 1
    end
    assert(B)()
    local sock = _G.MWRCWebSocket.sock
    return game, sock, state
end

local function test_pump_runs_multiple_ticks_per_frame_once_open()
    local game, sock, state = boot()
    eq(sock:is_open(), false, "the socket is still connecting before hello_ok")

    game.threadpool:update()
    eq(state.ticks, 0, "the pump must not tick a socket that is not open")

    sock:feed(HELLO_OK)
    eq(sock:is_open(), true, "the shim connection is open")
    game.threadpool:update()
    local first = state.ticks
    truthy(first > 1, "the pump must call LuaWebSockettick more than once per frame")
    game.threadpool:update()
    eq(state.ticks, first * 2, "the pump replays on every following frame")
    game.uninstall()
end

local function test_pump_is_skipped_inside_an_inbound_callback()
    local game, sock, state = boot()
    sock:feed(HELLO_OK)
    local handled = 0
    _G.MWRCClient.eventMgr:addEvent("PumpProbe", function()
        handled = handled + 1
        game.threadpool:update()
    end)
    sock:feed('{"type":"PumpProbe"}')
    eq(handled, 1, "the inbound handler ran")
    eq(state.ticks, 0, "the pump must not re-enter lws while dispatching a frame")
    game.threadpool:update()
    truthy(state.ticks > 0, "the pump resumes after the callback returns")
    game.uninstall()
end

local function test_reinjection_replaces_the_pump_callback()
    local game, _, state = boot()
    eq(#game.env.frame_callback, 1, "one pump callback registered")
    _G.MWRCClient = nil
    assert(B)()
    eq(#game.env.frame_callback, 1, "re-injection must not stack pump callbacks")
    local sock = _G.MWRCWebSocket.sock
    sock:feed(HELLO_OK)
    game.threadpool:update()
    truthy(state.ticks > 1, "the replacement pump runs")
    game.uninstall()
end

local function test_pump_stops_after_disconnect()
    local game, sock, state = boot()
    sock:feed(HELLO_OK)
    game.threadpool:update()
    local before = state.ticks
    truthy(before > 0, "pump ran while open")
    sock:disconnect()
    game.threadpool:update()
    eq(state.ticks, before, "a disconnected socket is not pumped")
    game.uninstall()
end

return {
    test_pump_runs_multiple_ticks_per_frame_once_open,
    test_pump_is_skipped_inside_an_inbound_callback,
    test_reinjection_replaces_the_pump_callback,
    test_pump_stops_after_disconnect,
}
