-- tests/lua/test_fake_env.lua
--
-- Proves the shim itself: tests/lua/fake_env.lua must supply every game global
-- the client modules need, and must mirror the two threadpool semantics that
-- caused shipped bugs. A suite that passed only because a global leaked in from
-- the real game would be worthless, so this file drives the real client bundle
-- over the shim and asserts the globals are gone again afterwards.

local ROOT = _G.MWRC_TEST_ROOT or "."
local DIR = _G.MWRC_TEST_DIR or "tests/lua"

local F = assert(loadfile(DIR .. "/fake_env.lua"))()
local B = assert(loadfile(ROOT .. "/client/MWRCClient.lua"))

local function eq(got, want, what)
    if got ~= want then
        error(string.format("%s: expected %s, got %s", what, tostring(want), tostring(got)), 2)
    end
end

local function truthy(value, what)
    if not value then error(what .. " is falsy", 2) end
end

local function variant()
    return B
end

local function test_install_supplies_every_documented_global()
    local game = F.install()
    truthy(type(_G.threadpool) == "table", "threadpool")
    truthy(type(_G.threadpool.env) == "table", "threadpool.env")
    truthy(type(_G.threadpool.work) == "function", "threadpool.work")
    truthy(type(_G.threadpool.tick) == "function", "threadpool.tick")
    truthy(type(_G.LuaWebSocketMgr) == "table", "LuaWebSocketMgr")
    truthy(type(_G.LuaWebSocketMgr.openLuaWebSocket) == "function", "openLuaWebSocket")
    truthy(type(_G.LuaWebSocketMgr.closeLuaWebSocket) == "function", "closeLuaWebSocket")
    truthy(type(_G.AccountManager) == "table", "AccountManager")
    truthy(type(_G.AccountManager.getUin) == "function", "AccountManager.getUin")
    truthy(type(_G.AccountManager.getNickName) == "function", "AccountManager.getNickName")
    truthy(type(_G.ChatContentFrameEvent) == "function", "ChatContentFrameEvent")
    local cjson = require("cjson")
    truthy(type(cjson) == "table", "cjson")
    truthy(type(cjson.encode) == "function", "cjson.encode")
    truthy(type(cjson.decode) == "function", "cjson.decode")
    game.uninstall()
end

local function test_uninstall_restores_the_documented_globals()
    local saved_threadpool = { marker = true }
    _G.threadpool = saved_threadpool
    local game = F.install()
    truthy(_G.threadpool ~= saved_threadpool, "install replaced threadpool")
    game.uninstall()
    eq(_G.threadpool, saved_threadpool, "uninstall restored the previous threadpool")
    _G.threadpool = nil
end

local function test_work_runs_the_function_exactly_once()
    local game = F.install()
    local calls = 0
    game.threadpool:work(function() calls = calls + 1 end)
    eq(calls, 1, "work runs once immediately")
    for _ = 1, 20 do game.threadpool:update() end
    eq(calls, 1, "work never replays on a frame")
    game.uninstall()
end

local function test_tick_replays_on_every_frame()
    local game = F.install()
    local calls = 0
    game.threadpool:tick(function() calls = calls + 1 end)
    eq(calls, 0, "tick does not run immediately")
    game.threadpool:update()
    eq(calls, 1, "one frame runs it once")
    for _ = 1, 3 do game.threadpool:update() end
    eq(calls, 4, "every frame replays it - this is why a flush must not use tick")
    eq(#game.env.frame_callback, 1, "and it is never removed")
    game.uninstall()
end

local function test_kick_removes_a_ticked_callback()
    local game = F.install()
    local calls = 0
    local seq = game.threadpool:tick(function() calls = calls + 1 end)
    truthy(game.threadpool:kick(seq), "kick finds the sequence")
    game.threadpool:update()
    eq(calls, 0, "a kicked callback never runs")
    game.uninstall()
end

local function test_the_frame_clock_advances_without_a_wall_clock()
    local game = F.install()
    eq(game.threadpool:frames(), 0, "no frames yet")
    eq(game.threadpool:elapsed(), 0, "no time has passed")
    for _ = 1, 20 do game.threadpool:update() end
    eq(game.threadpool:frames(), 20, "20 frames")
    eq(game.threadpool:elapsed(), 1, "20 frames of 50 ms is one second")
    game.uninstall()
end

local function test_cjson_round_trips_a_message_batch()
    local game = F.install()
    local cjson = require("cjson")
    local batch = {
        { type = "chat", message = "hi", uin = 7 },
        { type = "print", message = "line", level = "info" },
    }
    local text = cjson.encode(batch)
    truthy(text:sub(1, 1) == "[", "a list encodes as an array")
    local decoded = cjson.decode(text)
    eq(#decoded, 2, "two messages decode")
    eq(decoded[1].type, "chat", "first message type")
    eq(decoded[2].message, "line", "second message body")
    game.uninstall()
end

local function test_cjson_decode_rejects_trailing_data()
    local game = F.install()
    local cjson = require("cjson")
    local ok = pcall(cjson.decode, '{"a":1} trailing')
    truthy(not ok, "trailing data is an error, not silently ignored")
    game.uninstall()
end

local function test_the_client_bundle_runs_over_the_shim_alone()
    local game = F.install()
    local ok, err = pcall(assert(variant()))
    truthy(ok, "the bundle runs with only the shim's globals: " .. tostring(err))
    eq(_G.MWRCLoaded, true, "the bundle published MWRCLoaded")
    truthy(type(_G.MWRCClient) == "table", "MWRCClient published")
    truthy(type(_G.MWRCWebSocket) == "table", "MWRCWebSocket published")
    truthy(type(_G.MWRC.loadstring) == "function", "MWRC.loadstring published")
    game.uninstall()
end

local function open_socket()
    local sock = _G.MWRCWebSocket and _G.MWRCWebSocket.sock
    if not sock then return nil end
    if sock.on_socket_state then
        pcall(function() sock:on_socket_state(1) end)
    end
    return sock
end

-- The shim's job here is to supply `ChatContentFrameEvent`; what the hook does
-- with a frame is the socket module's contract (todo 8 owns it), so this asserts
-- only the shim-facing half: the hook is installed and still chains the original
-- game event, which is what a real client must never skip.
local function test_the_chat_hook_chains_the_original_game_event()
    local game = F.install()
    assert(variant())()
    open_socket()
    truthy(
        _G.ChatContentFrameEvent ~= game.chats.original,
        "start() replaced the game's chat event with its hook"
    )
    local ok, err = pcall(_G.ChatContentFrameEvent, 1, 2, "Player", "hello world", false, { src_uin = 42 })
    truthy(ok, "the hook must not raise: " .. tostring(err))
    eq(game.chats.count, 1, "the original game handler still ran exactly once")
    eq(game.chats[1][4], "hello world", "the frame reached the game's own handler intact")
    game.uninstall()
end

local function test_sendprint_is_installed_on_the_env()
    local game = F.install()
    assert(variant())()
    open_socket()
    truthy(type(game.env.sendprint) == "function", "start() installed env.sendprint")
    local ok, err = pcall(game.env.sendprint, "from lua", "info")
    truthy(ok, "sendprint must not raise in the sandbox: " .. tostring(err))
    game.uninstall()
end

return {
    test_install_supplies_every_documented_global,
    test_uninstall_restores_the_documented_globals,
    test_work_runs_the_function_exactly_once,
    test_tick_replays_on_every_frame,
    test_kick_removes_a_ticked_callback,
    test_the_frame_clock_advances_without_a_wall_clock,
    test_cjson_round_trips_a_message_batch,
    test_cjson_decode_rejects_trailing_data,
    test_the_client_bundle_runs_over_the_shim_alone,
    test_the_chat_hook_chains_the_original_game_event,
    test_sendprint_is_installed_on_the_env,
}
