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

local function boot(extra_cfg)
    local game = F.install()
    local saved_cfg = rawget(_G, "MWRC_CONFIG")
    if extra_cfg ~= nil then
        rawset(_G, "MWRC_CONFIG", extra_cfg)
    else
        rawset(_G, "MWRC_CONFIG", nil)
    end
    local state = { ticks = 0 }
    game.websocket.LuaWebSockettick = function()
        state.ticks = state.ticks + 1
    end
    assert(B)()
    rawset(_G, "MWRC_CONFIG", saved_cfg)
    local sock = _G.MWRCWebSocket.sock
    return game, sock, state
end

local function step(game, frame_ms)
    local target = game.env.msec + frame_ms
    game.env.msec = target - 50
    game.threadpool:update()
end

local function test_pump_runs_multiple_ticks_per_frame_once_open()
    local game, sock, state = boot()
    eq(sock:is_open(), false, "the socket is still connecting before hello_ok")

    game.threadpool:update()
    eq(state.ticks, 0, "the pump must not tick a socket that is not open")

    sock:feed(HELLO_OK)
    eq(sock:is_open(), true, "the shim connection is open")
    step(game, 50)
    local first = state.ticks
    truthy(first > 1, "the pump must call LuaWebSockettick more than once per frame")
    step(game, 50)
    local stats = _G.MWRCClient:get_tick_pump()
    eq(state.ticks - first, stats.effective_ticks, "the frame used the reported tick budget")
    eq(stats.effective_ticks, 48, "960 Hz over a 50 ms frame is 48 ticks")
    game.uninstall()
end

local function test_auto_pump_adapts_to_frame_interval()
    local game, sock, state = boot()
    sock:feed(HELLO_OK)
    game.threadpool:update()
    game.env.msec = 10
    game.threadpool:update()
    local stats = _G.MWRCClient:get_tick_pump()
    eq(stats.mode, "auto", "auto mode is the default")
    eq(stats.frame_ms, 10, "the pump measured the 10 ms frame")
    eq(stats.effective_ticks, 10, "960 Hz over a 10 ms frame is 10 ticks")
    eq(state.ticks, 16 + 10, "the fast frame pumped only 10 ticks")
    game.uninstall()
end

local function test_fixed_and_off_modes_override_auto()
    local game, sock, state = boot()
    sock:feed(HELLO_OK)
    local stats = _G.MWRCClient:set_tick_pump(5)
    eq(stats.mode, "fixed", "a number selects fixed mode")
    eq(stats.ticks, 5, "fixed mode stores the requested ticks")
    eq(stats.effective_ticks, 5, "fixed mode reports the fixed budget")
    step(game, 50)
    eq(state.ticks, 5, "a fixed frame pumped exactly 5 ticks")

    stats = _G.MWRCClient:set_tick_pump(0)
    eq(stats.mode, "off", "zero disables the pump")
    eq(stats.effective_ticks, 0, "off mode reports zero ticks")
    step(game, 50)
    eq(state.ticks, 5, "off mode pumps nothing")

    stats = _G.MWRCClient:set_tick_pump("auto")
    eq(stats.mode, "auto", "a mode string returns to auto")
    local ok, err = _G.MWRCClient:set_tick_pump("nope")
    eq(ok, nil, "an unknown mode is refused")
    truthy(type(err) == "string", "the refusal explains the bad mode")
    game.uninstall()
end

local function test_set_tick_pump_merges_and_clamps_fields()
    local game, sock = boot()
    sock:feed(HELLO_OK)
    local stats = _G.MWRCClient:set_tick_pump({
        mode = "auto",
        target_hz = 1200,
        min_ticks = 2,
        max_ticks = 4,
        boost_hz = 5000,
        boost_ms = 200,
    })
    eq(stats.target_hz, 1200, "target_hz was stored")
    eq(stats.min_ticks, 2, "min_ticks was stored")
    eq(stats.max_ticks, 4, "max_ticks was stored")
    eq(stats.boost_hz, 5000, "boost_hz was stored")
    eq(stats.boost_ms, 200, "boost_ms was stored")

    stats = _G.MWRCClient:set_tick_pump({ target_hz = 800 })
    eq(stats.mode, "auto", "a partial update keeps the mode")
    eq(stats.target_hz, 800, "a partial update changes only its field")
    eq(stats.boost_hz, 5000, "other fields are preserved")

    stats = _G.MWRCClient:set_tick_pump({ min_ticks = 10, max_ticks = 3 })
    eq(stats.max_ticks, 10, "max_ticks is raised to keep min <= max")
    stats = _G.MWRCClient:set_tick_pump({ max_ticks = 99999 })
    eq(stats.max_ticks, 1024, "max_ticks is clamped")
    local ok, err = _G.MWRCClient:set_tick_pump({ target_hz = "bad" })
    eq(ok, nil, "a non-numeric field is refused")
    truthy(type(err) == "string", "the refusal names the bad field")
    game.uninstall()
end

local function test_large_traffic_boosts_auto_mode_and_expires()
    local game, sock, state = boot()
    sock:feed(HELLO_OK)
    _G.MWRCClient:set_tick_pump({
        mode = "auto",
        target_hz = 1000,
        boost_hz = 4000,
        boost_ms = 100,
        min_ticks = 0,
        max_ticks = 1000,
    })
    game.threadpool:update()
    step(game, 50)
    local before = state.ticks
    _G.MWRCWebSocket:send(string.rep("x", 16384))
    step(game, 50)
    local boosted = _G.MWRCClient:get_tick_pump()
    eq(boosted.boosted, true, "a large send arms the boost window")
    eq(state.ticks - before, 200, "boosted 4000 Hz over 50 ms is 200 ticks")
    step(game, 50)
    step(game, 50)
    local expired = _G.MWRCClient:get_tick_pump()
    eq(expired.boosted, false, "the boost window expires")
    eq(expired.effective_ticks, 50, "the base 1000 Hz budget is back")
    game.uninstall()
end

local function test_payload_hint_arms_boost_before_the_large_frame()
    local game, sock, state = boot()
    sock:feed(HELLO_OK)
    _G.MWRCClient:set_tick_pump({
        mode = "auto",
        target_hz = 1000,
        boost_hz = 4000,
        boost_ms = 100,
        min_ticks = 0,
        max_ticks = 1000,
    })
    game.threadpool:update()
    step(game, 50)
    local before = state.ticks
    sock:feed('{"protocol":1,"type":"payload_hint","data":{"bytes":16384}}')
    eq(_G.MWRCClient:get_tick_pump().boosted, true, "the hint arms the boost window")
    step(game, 50)
    eq(state.ticks - before, 200, "the next frame already runs boosted")
    game.uninstall()
end

local function test_client_config_can_seed_the_pump()
    local game, sock = boot({
        host = "127.0.0.1",
        port = 11455,
        token = "",
        pump_ticks = 7,
    })
    sock:feed(HELLO_OK)
    local stats = _G.MWRCClient:get_tick_pump()
    eq(stats.mode, "fixed", "pump_ticks seeds fixed mode")
    eq(stats.ticks, 7, "pump_ticks sets the fixed budget")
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
    _G.MWRCClient:set_tick_pump(7)
    eq(#game.env.frame_callback, 1, "one pump callback registered")
    _G.MWRCClient = nil
    assert(B)()
    eq(#game.env.frame_callback, 1, "re-injection must not stack pump callbacks")
    local stats = _G.MWRCClient:get_tick_pump()
    eq(stats.ticks, 7, "re-injection keeps the adjusted fixed budget")
    local sock = _G.MWRCWebSocket.sock
    sock:feed(HELLO_OK)
    game.threadpool:update()
    eq(state.ticks, 7, "the replacement pump runs at the preserved budget")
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
    test_auto_pump_adapts_to_frame_interval,
    test_fixed_and_off_modes_override_auto,
    test_set_tick_pump_merges_and_clamps_fields,
    test_large_traffic_boosts_auto_mode_and_expires,
    test_payload_hint_arms_boost_before_the_large_frame,
    test_client_config_can_seed_the_pump,
    test_pump_is_skipped_inside_an_inbound_callback,
    test_reinjection_replaces_the_pump_callback,
    test_pump_stops_after_disconnect,
}
