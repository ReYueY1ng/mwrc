-- tests/lua/test_client_frames.lua
--
-- Suite for client/Main.lua's inbound frame contract.
--
-- The server puts a full envelope on the wire: {protocol, type, data}. The
-- published client now queues envelopes going out too, but a downlink may still
-- arrive in either shape during migration. onMessage reads `type` from the
-- frame, unwraps `data` when it is a table, and hands the payload - never the
-- envelope - to the event manager.
--
-- The cases below pin both halves: an enveloped downlink reaches its payload,
-- a flat one still does, and a frame whose `data` is not a table falls back to
-- the frame instead of raising. The sendRemoteEvent cases pin the outbound
-- path: an envelope with the caller's payload under `data`, and nothing of that
-- payload flat beside `type`.
--
-- Each case drives the real bundle over tests/lua/fake_env.lua, so a change to
-- either Main.lua or the shim shows up here.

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

local HELLO_OK = '{"protocol":1,"type":"hello_ok","data":{"protocol":1}}'

-- Installs the shim, runs the bundle, and opens the connection so that any
-- print the client emits lands in game.frames.
local function boot()
    local game = F.install()
    assert(B)()
    local sock = _G.MWRCWebSocket.sock
    sock:feed(HELLO_OK)
    eq(sock:is_open(), true, "the shim connection is open before the case runs")
    return game, sock
end

-- Every frame the client wrote, decoded. A queued send is wrapped in a JSON
-- array by the batch in Main.lua, a raw string send is not; both shapes are
-- returned as a flat list of message tables.
local function sent(game)
    local out = {}
    for i = 1, #game.frames do
        local ok, decoded = pcall(game.cjson.decode, game.frames[i])
        if ok and type(decoded) == "table" then
            if decoded.type then
                out[#out + 1] = decoded
            else
                for j = 1, #decoded do
                    if type(decoded[j]) == "table" and decoded[j].type then
                        out[#out + 1] = decoded[j]
                    end
                end
            end
        end
    end
    return out
end

local function prints(game)
    local out = {}
    local all = sent(game)
    for i = 1, #all do
        if all[i].type == "print" then out[#out + 1] = all[i] end
    end
    return out
end

local function capture(name)
    local seen = {}
    local handle = _G.MWRCClient.eventMgr:addEvent(name, function(message)
        seen[#seen + 1] = message
    end)
    return seen, handle
end

local function test_an_enveloped_loadstring_evaluates_its_message()
    local game, sock = boot()
    _G.MWRC_8B_EVAL = 0
    sock:feed('{"protocol":1,"type":"loadstring","data":{"message":"MWRC_8B_EVAL = 1 + 1","noprint":true}}')
    eq(_G.MWRC_8B_EVAL, 2, "the enveloped message actually ran")
    _G.MWRC_8B_EVAL = nil
    game.uninstall()
end

local function test_an_enveloped_loadstring_reports_its_result()
    local game, sock = boot()
    sock:feed('{"protocol":1,"type":"loadstring","data":{"message":"return 1+1"}}')
    local out = prints(game)
    eq(#out, 1, "one print came back for the enveloped loadstring")
    truthy(out[1].message:find("[2] = 2", 1, true) ~= nil,
        "the printed result is the evaluated value, got " .. tostring(out[1].message))
    game.uninstall()
end

local function test_a_flat_loadstring_still_evaluates()
    local game, sock = boot()
    _G.MWRC_8B_EVAL = 0
    sock:feed('{"type":"loadstring","message":"MWRC_8B_EVAL = 40 + 2","noprint":true}')
    eq(_G.MWRC_8B_EVAL, 42, "the legacy flat message still ran")
    _G.MWRC_8B_EVAL = nil
    game.uninstall()
end

local function test_an_enveloped_event_delivers_the_payload()
    local game, sock = boot()
    local seen = capture("EchoRequest")
    sock:feed('{"protocol":1,"type":"EchoRequest","data":{"text":"hi"}}')
    eq(#seen, 1, "the handler ran once")
    eq(seen[1].text, "hi", "the handler got the payload field")
    eq(seen[1].data, nil, "the handler did not get the envelope's data key")
    eq(seen[1].protocol, nil, "the handler did not get the envelope itself")
    game.uninstall()
end

local function test_a_flat_event_still_delivers_the_payload()
    local game, sock = boot()
    local seen = capture("EchoRequest")
    sock:feed('{"type":"EchoRequest","text":"hi"}')
    eq(#seen, 1, "the handler ran once")
    eq(seen[1].text, "hi", "a flat frame keeps working")
    game.uninstall()
end

local function test_an_enveloped_showmsg_uses_the_payload_message()
    local game, sock = boot()
    sock:feed('{"protocol":1,"type":"showmsg","data":{"message":"hello"}}')
    eq(game.chats.count, 1, "ChatContentFrameEvent was called once")
    eq(game.chats[1][4], "hello", "the payload message reached the chat frame")
    eq(game.chats[1][6].src_uin, game.account.uin, "the sender uin came from AccountManager")
    game.uninstall()
end

local function test_non_table_data_falls_back_to_the_frame()
    local game, sock = boot()
    local seen = capture("EchoRequest")
    local ok, err = pcall(function()
        sock:feed('{"type":"EchoRequest","data":5,"text":"fallback"}')
    end)
    truthy(ok, "a non-table data must not raise: " .. tostring(err))
    eq(#seen, 1, "the handler still ran")
    eq(seen[1].text, "fallback", "the frame itself was dispatched")
    game.uninstall()
end

-- The outbound `init` frame is built inside socket.new's on_state closure, so
-- the helper that reads the uin has to be declared before that closure exists.
-- Each case installs its own AccountManager flavour, opens the connection, and
-- reads the init frame the client queued.
local function boot_with_account(account)
    local game = F.install()
    _G.AccountManager = account
    assert(B)()
    local sock = _G.MWRCWebSocket.sock
    sock:feed(HELLO_OK)
    return game, sock
end

local function init_frames(game)
    local out = {}
    local all = sent(game)
    for i = 1, #all do
        if all[i].type == "init" then out[#out + 1] = all[i] end
    end
    return out
end

local function test_init_frame_reads_a_method_style_get_uin()
    -- getUin = function(self) raises on a dot call, so a raw dot call in the
    -- open handler would queue nothing at all.
    local game = boot_with_account({ uin = 42, getUin = function(self) return self.uin end })
    local out = init_frames(game)
    eq(#out, 1, "the open handler queued one init frame")
    eq(out[1].uin, 42, "the method-style uin reached the init frame")
    game.uninstall()
end

local function test_init_frame_reads_a_dot_style_get_uin()
    local game = boot_with_account({ getUin = function() return 7 end })
    local out = init_frames(game)
    eq(#out, 1, "the open handler queued one init frame")
    eq(out[1].uin, 7, "the dot-style uin reached the init frame")
    game.uninstall()
end

local function test_init_frame_survives_a_missing_account_manager()
    local ok, game = pcall(boot_with_account, nil)
    truthy(ok, "a missing AccountManager must not raise: " .. tostring(game))
    local out = init_frames(game)
    eq(#out, 1, "the open handler still queued an init frame")
    eq(out[1].uin, nil, "the init frame carries no uin")
    game.uninstall()
end

local function test_send_remote_event_emits_a_data_envelope()
    local game = boot()
    local data = { a = 1 }
    truthy(_G.MWRCClient:sendRemoteEvent("X", data), "sendRemoteEvent accepted the payload")
    local out = sent(game)
    local last = out[#out]
    eq(last.type, "X", "the frame type is the event name")
    truthy(type(last.data) == "table", "the payload is wrapped under data")
    eq(last.data.a, 1, "the payload field sits inside data")
    eq(last.a, nil, "the payload is not also flat beside type")
    eq(data.type, nil, "the caller's table was stamped with type")
    eq(data.a, 1, "the caller's table lost its payload")
    eq(data.data, nil, "the caller's table gained a nested data")
    game.uninstall()
end

local function test_send_remote_event_rejects_bad_payloads_without_sending()
    local game = boot()
    local before = #sent(game)
    local ok, message = _G.MWRCClient:sendRemoteEvent("X", "not a table")
    eq(ok, false, "a non-table payload was accepted")
    eq(message, "data must be table", "the non-table refusal message")
    local ok_type, type_message = _G.MWRCClient:sendRemoteEvent("X", { type = "Y" })
    eq(ok_type, false, "a payload carrying type was accepted")
    eq(type_message, "data must not contain type", "the type-clash refusal message")
    eq(#sent(game), before, "a refused payload still queued a frame")
    game.uninstall()
end

-- The root cause behind the measured state: genv.MWRCWebSocket is published
-- before sock is assigned, so anything that failed while building the socket used
-- to abort the module body and leave that global with no `sock` field at all,
-- which is exactly `ws=true, sock=nil`.
local function test_a_load_without_a_transport_still_completes()
    local game = F.install()
    local real = _G.LuaWebSocketMgr
    _G.LuaWebSocketMgr = nil

    local ok, err = pcall(B)
    truthy(ok, "the bundle raised out of its own module body: " .. tostring(err))
    truthy(_G.MWRCWebSocket ~= nil, "the client is published")
    truthy(_G.MWRCLoaded == true, "the bundle finished loading")
    eq(_G.MWRCWebSocket.sock, nil, "no socket exists without a transport")

    -- The published client is still usable and still recovers.
    _G.MWRCClient.started = nil
    eq(_G.MWRCClient:start(), false, "start() reported success with no transport")
    _G.LuaWebSocketMgr = real
    eq(_G.MWRCWebSocket:connect(), true, "connect() built a socket once a transport existed")
    game.uninstall()
end

-- A client with no socket must not raise into the game VM: that is what took the
-- game down when the client was injected with nothing listening. With no
-- websocket manager there is nothing to connect through either, so `sock` stays
-- absent for the whole case.
local function test_a_missing_socket_never_raises()
    local game = F.install()
    assert(B)()
    local ws = _G.MWRCWebSocket
    local sendprint = _G.threadpool.env.sendprint
    _G.LuaWebSocketMgr = nil
    ws.sock = nil

    local ok_send, sent = pcall(function() return ws:send({ type = "print", message = "x" }) end)
    local ok_print, printed = pcall(function() return ws:sendPrint("x") end)
    local ok_tagged, tagged = pcall(function() return ws:sendPrintWithTag("Tag", "x") end)
    local ok_state, stated = pcall(function() return ws:onStateChange(1) end)
    local ok_disconnect, disconnected = pcall(function() return ws:disconnect() end)
    local ok_connect, connected = pcall(function() return ws:connect() end)
    -- start() installs this closure into the game's threadpool, which calls it
    -- asynchronously, so it has to survive the socket disappearing too.
    local ok_bridge, bridged = pcall(sendprint, "from the game", "info")

    truthy(ok_send, "send raised on a nil sock: " .. tostring(sent))
    eq(sent, false, "send reported a write with no socket")
    truthy(ok_print, "sendPrint raised on a nil sock: " .. tostring(printed))
    eq(printed, false, "sendPrint reported a write with no socket")
    truthy(ok_tagged, "sendPrintWithTag raised on a nil sock: " .. tostring(tagged))
    eq(tagged, false, "sendPrintWithTag reported a write with no socket")
    truthy(ok_state, "onStateChange raised on a nil sock: " .. tostring(stated))
    eq(stated, false, "onStateChange reported a state change with no socket")
    truthy(ok_disconnect, "disconnect raised on a nil sock: " .. tostring(disconnected))
    eq(disconnected, false, "disconnect reported success with no socket")
    truthy(ok_connect, "connect raised on a nil sock: " .. tostring(connected))
    eq(connected, false, "connect reported success with no transport")
    truthy(ok_bridge, "the sendprint closure raised on a nil sock: " .. tostring(bridged))
    eq(bridged, false, "the sendprint closure reported a write with no socket")
    _G.LuaWebSocketMgr = game.websocket
    game.uninstall()
end

-- start() used to claim `started` before it touched the socket, so one failed
-- start with the server down latched the client off for the whole session.
local function test_a_failed_start_can_start_again_once_a_socket_exists()
    local game = F.install()
    assert(B)()
    local ws = _G.MWRCWebSocket
    local client = _G.MWRCClient

    -- Injected with nothing listening and no transport to build a socket from.
    _G.LuaWebSocketMgr = nil
    ws.sock = nil
    client.started = nil
    eq(client:start(), false, "start() reported success with no transport to connect through")
    eq(client.started == true, false, "a failed start left the client started, so it can never recover")

    -- The server comes up later; the same client must be able to start then.
    _G.LuaWebSocketMgr = game.websocket
    eq(client:start(), true, "start() refused to retry once a transport existed")
    eq(client.started, true, "a successful retry marked the client started")
    truthy(ws.sock ~= nil, "the retry built a socket")
    ws.sock:feed(HELLO_OK)
    eq(ws.sock:is_open(), true, "the retried start reached open")
    game.uninstall()
end

-- Guarding the failure path must not cost the healthy one.
local function test_a_normal_start_connects_and_reaches_open()
    local game = F.install()
    assert(B)()
    local ws = _G.MWRCWebSocket
    local client = _G.MWRCClient

    ws.sock:disconnect()
    client.started = nil
    eq(client:start(), true, "start() reported failure with a working transport")
    eq(client.started, true, "start() marked the client started")
    ws.sock:feed(HELLO_OK)
    eq(ws.sock:is_open(), true, "the socket reached open after start()")
    game.uninstall()
end

-- Re-injecting is how a user changes host/port/token without restarting the game.
-- The bundle used to keep `websocket.sock` via `sock or socket.new(...)`, so the old
-- endpoint stayed in use forever, and start() returned early on `started`, leaving no
-- error to explain why nothing moved.
local function test_reinjection_moves_the_socket_to_the_new_port()
    local game = F.install()
    _G.MWRC_CONFIG = { host = "127.0.0.1", port = 11455, token = "tokA" }
    assert(B)()
    local first = _G.MWRCWebSocket.sock
    eq(first:url(), "ws://127.0.0.1:11455", "first injection endpoint")

    _G.MWRC_CONFIG = { host = "127.0.0.1", port = 12999, token = "tokB" }
    _G.MWRCClient = nil
    assert(B)()
    local second = _G.MWRCWebSocket.sock

    eq(second:url(), "ws://127.0.0.1:12999", "re-injection must move to the new port")
    truthy(first ~= second, "re-injection reused the old socket object")
    game.uninstall()
end

local function test_reinjection_with_the_same_endpoint_keeps_the_socket()
    local game = F.install()
    _G.MWRC_CONFIG = { host = "127.0.0.1", port = 12998, token = "tokC" }
    assert(B)()
    local first = _G.MWRCWebSocket.sock

    _G.MWRCClient = nil
    assert(B)()

    truthy(first == _G.MWRCWebSocket.sock, "an unchanged endpoint should not rebuild the socket")
    game.uninstall()
end

local function test_reinjection_with_a_new_token_rebuilds_the_socket()
    local game = F.install()
    _G.MWRC_CONFIG = { host = "127.0.0.1", port = 12997, token = "tokD" }
    assert(B)()
    local first = _G.MWRCWebSocket.sock

    _G.MWRC_CONFIG = { host = "127.0.0.1", port = 12997, token = "tokE" }
    _G.MWRCClient = nil
    assert(B)()

    truthy(first ~= _G.MWRCWebSocket.sock,
        "a token change must rebuild the socket, otherwise the old token keeps being sent")
    game.uninstall()
end

-- A re-injection that changes only the port still reloads this file in the same
-- process, so the chat hook is installed again. Wrapping the already-wrapped
-- function made every game message report 2, then 3 times.
local function test_reinjection_does_not_stack_the_chat_hook()
    local game = F.install()
    _G.MWRC_CONFIG = { host = "127.0.0.1", port = 11455, token = "tokA" }
    assert(B)()
    _G.MWRCWebSocket.sock:feed(HELLO_OK)
    truthy(_G.MWRCClient:start(), "the first load started")
    _G.ChatContentFrameEvent(nil, 0, "Ada", "first", false, { src_uin = 7 })

    _G.MWRC_CONFIG = { host = "127.0.0.1", port = 13000, token = "tokA" }
    _G.MWRCClient = nil
    _G.MWRCWebSocket = nil
    assert(B)()
    _G.MWRCWebSocket.sock:feed(HELLO_OK)
    truthy(_G.MWRCClient:start(), "the second load started")
    _G.ChatContentFrameEvent(nil, 0, "Ada", "second", false, { src_uin = 7 })

    local chats = 0
    local all = sent(game)
    for i = 1, #all do
        if all[i].type == "chat" then chats = chats + 1 end
    end
    eq(chats, 2, "one report per game message across a re-injection")
    game.uninstall()
end

-- /dump <expr> must print the value as a table, not the dump of a string that
-- already contains the dump of the value.
local function test_enveloped_loadstring_send_dump_prints_the_value()
    local game, sock = boot()
    sock:feed('{"protocol":1,"type":"loadstring","data":{"message":"return MWRCClient.send_dump({a=1}, {mode=\'indent\', max_depth=3})","noprint":true}}')
    local out = prints(game)
    eq(#out, 1, "one print frame")
    truthy(out[1].message:find('["a"] = 1', 1, true) ~= nil, "the value was dumped as a table")
    truthy(out[1].message:find('\\"a\\"', 1, true) == nil, "the dump was not nested in a quoted string")
    eq(out[1].tag, "dump", "the print carries the dump tag")
    game.uninstall()
end

-- dump_to_file answers with a dump_result envelope, so the server's /dump --file
-- report is real instead of waiting for a handler that never existed.
local function test_dump_to_file_sends_a_result_envelope()
    local game, sock = boot()
    local saved_io = _G.io
    _G.io = {
        open = function(path, _mode)
            local handle = { text = "" }
            function handle:write(text)
                self.text = self.text .. text
                return true
            end
            function handle:close() return true end
            saved_io.open(path, "wb"):write(handle.text)
            return handle
        end,
    }
    sock:feed('{"protocol":1,"type":"dump_to_file","data":{"expr":"return {a=1}","path":"/tmp/x.lua","max_depth":2}}')
    _G.io = saved_io
    local out = sent(game)
    local result = nil
    for i = 1, #out do
        if out[i].type == "dump_result" then result = out[i].data end
    end
    truthy(result ~= nil, "a dump_result envelope was sent")
    eq(result.ok, true, "the write reported success")
    eq(result.path, "/tmp/x.lua", "the written path came back")
    truthy((result.bytes or 0) > 0, "the byte count is reported")
    game.uninstall()
end

-- Three globals are the only way the game VM can call back into this client:
-- bind() publishes the two websocket callbacks and start() installs the
-- sendprint bridge. The engine calls all three directly, so an error raised
-- inside one escapes into the game; each case below hands one entrypoint junk
-- and demands a pcall-clean call.
local function test_data_callback_survives_hostile_input()
    local game, sock = boot()
    local seen = capture("EchoRequest")
    local callback = _G.MWRCWebSocketDataCallback
    truthy(type(callback) == "function", "bind() published the data callback")

    -- A nil argument leaves a hole in a table literal, so it is called apart.
    local inputs = { "not json", "", 42, {}, true }
    for i = 1, #inputs do
        local ok, err = pcall(callback, sock, inputs[i])
        truthy(ok, "the data callback raised on input #" .. i .. ": " .. tostring(err))
    end
    local ok_nil, err_nil = pcall(callback, sock, nil)
    truthy(ok_nil, "the data callback raised on a nil frame: " .. tostring(err_nil))

    -- Swallowing junk must not cost the healthy path: the same callback still
    -- delivers a well-formed frame to its handler.
    local ok, err = pcall(callback, sock, '{"type":"EchoRequest","text":"hi"}')
    truthy(ok, "the data callback raised on a valid frame: " .. tostring(err))
    eq(#seen, 1, "the valid frame still reached its handler")
    eq(seen[1].text, "hi", "the valid frame still carried its payload")

    -- Junk protects nothing if the entrypoint only survives well-formed data:
    -- feed() can fail under it, and the engine would see that. Swap the layer
    -- beneath the callback for one that raises and demand the entrypoint still
    -- returns, which is the pcall in bind() and nowhere else.
    sock.feed = function() error("the frame layer exploded") end
    local ok_wrapped, err_wrapped = pcall(callback, sock, "x")
    truthy(ok_wrapped, "a raising frame layer escaped the data callback: " .. tostring(err_wrapped))
    game.uninstall()
end

local function test_state_callback_survives_hostile_input()
    local game, sock = boot()
    local callback = _G.MWRCWebSocketStateCallback
    truthy(type(callback) == "function", "bind() published the state callback")

    -- The game reports the handshake as a number, but a shutdown or a plugin can
    -- hand any value to the same entrypoint, so every shape has to be survivable.
    local states = { 0, 1, 2, 3, -1, 999, "open", {}, true }
    for i = 1, #states do
        local ok, err = pcall(callback, sock, states[i])
        truthy(ok, "the state callback raised on state #" .. i .. ": " .. tostring(err))
    end
    local ok_nil, err_nil = pcall(callback, sock, nil)
    truthy(ok_nil, "the state callback raised on a nil state: " .. tostring(err_nil))

    -- The same demand as the data callback: a state machine that fails beneath
    -- the entrypoint must not carry its error into the engine.
    sock.on_socket_state = function() error("the state machine exploded") end
    local ok_wrapped, err_wrapped = pcall(callback, sock, 1)
    truthy(ok_wrapped, "a raising state machine escaped the state callback: " .. tostring(err_wrapped))
    game.uninstall()
end

local function test_sendprint_closure_survives_hostile_input()
    local game = boot()
    local sendprint = game.env.sendprint
    truthy(type(sendprint) == "function", "start() installed the sendprint bridge")
    -- The bridge is called asynchronously by the game, including after the
    -- socket has gone; a nil sock must answer instead of raising.
    _G.MWRCWebSocket.sock = nil

    local calls = {
        { "x" },
        { "x", 1 },
        { nil },
        { {} },
        { 42, "bad" },
    }
    for i = 1, #calls do
        local args = calls[i]
        local ok, err = pcall(sendprint, args[1], args[2])
        truthy(ok, "the sendprint bridge raised on call #" .. i .. ": " .. tostring(err))
    end

    -- The shim's own sendprint returns nil, this bridge returns false, so a
    -- bridge that start() never installed cannot pass for one that did.
    local _, answered = pcall(sendprint, "x")
    eq(answered, false, "start() did not install its sendprint bridge")
    game.uninstall()
end

-- With no LuaWebSocketMgr there is no transport, so bind() never runs and start()
-- returns before installing its own bridge: all three entrypoints are absent, and
-- the game keeps its own sendprint. The client must load cleanly and publish
-- nothing dangling, then publish a working trio once a transport appears.
local function test_game_callbacks_survive_without_a_transport()
    local game = F.install()
    _G.LuaWebSocketMgr = nil
    _G.MWRCWebSocketDataCallback = nil
    _G.MWRCWebSocketStateCallback = nil
    assert(B)()

    eq(_G.MWRCWebSocketDataCallback, nil, "a transport-less load published a data callback")
    eq(_G.MWRCWebSocketStateCallback, nil, "a transport-less load published a state callback")
    eq(_G.MWRCWebSocket.sock, nil, "no socket exists without a transport")
    truthy(_G.MWRCLoaded == true, "the bundle finished loading without a transport")

    -- Whatever sendprint the environment holds, the game calls it directly, so a
    -- junk argument must not raise out of it.
    local ok_env, err_env = pcall(_G.threadpool.env.sendprint, "x")
    truthy(ok_env, "the environment sendprint raised with no transport: " .. tostring(err_env))

    -- A transport that arrives later must restore the whole trio, each of them
    -- junk-proof, and the installed bridge must answer a vanished socket.
    _G.LuaWebSocketMgr = game.websocket
    _G.MWRCClient.started = nil
    eq(_G.MWRCClient:start(), true, "start() reported failure once a transport existed")
    local sock = _G.MWRCWebSocket.sock
    truthy(type(_G.MWRCWebSocketDataCallback) == "function", "bind() published the data callback")
    truthy(type(_G.MWRCWebSocketStateCallback) == "function", "bind() published the state callback")
    local ok_data, err_data = pcall(_G.MWRCWebSocketDataCallback, sock, "not json")
    truthy(ok_data, "the republished data callback raised: " .. tostring(err_data))
    local ok_state, err_state = pcall(_G.MWRCWebSocketStateCallback, sock, "open")
    truthy(ok_state, "the republished state callback raised: " .. tostring(err_state))

    local sendprint = _G.threadpool.env.sendprint
    _G.MWRCWebSocket.sock = nil
    local ok_print, printed = pcall(sendprint, "x")
    truthy(ok_print, "the installed sendprint bridge raised on a nil sock: " .. tostring(printed))
    eq(printed, false, "the installed sendprint bridge reported a write with no socket")
    game.uninstall()
end


-- The server sends an envelope {"type":"ping","id":"req-1","data":{}}; the reply
-- has to carry that id back or Gateway.send_request can never match it.
local function test_a_ping_envelope_is_answered_with_the_same_id()
    local game, sock = boot()
    sock:feed('{"protocol":1,"type":"ping","id":"req-7","data":{}}')
    local pongs = {}
    local all = sent(game)
    for i = 1, #all do
        if all[i].type == "pong" then pongs[#pongs + 1] = all[i] end
    end
    eq(#pongs, 1, "one pong per ping")
    eq(pongs[1].id, "req-7", "the pong carries the request id from the envelope")
    game.uninstall()
end

local function test_a_dump_to_file_envelope_answers_with_the_same_id()
    local game, sock = boot()
    local saved_io = _G.io
    _G.io = {
        open = function(_path, _mode)
            local handle = {}
            function handle:write(_text) return true end
            function handle:close() return true end
            return handle
        end,
    }
    sock:feed('{"protocol":1,"type":"dump_to_file","id":"req-3","data":{"expr":"return 1","path":"/tmp/x.lua"}}')
    _G.io = saved_io
    local result = nil
    local all = sent(game)
    for i = 1, #all do
        if all[i].type == "dump_result" then result = all[i] end
    end
    truthy(result ~= nil, "a dump_result was sent")
    eq(result.id, "req-3", "the reply carries the request id so send_request resolves")
    game.uninstall()
end

return {
    test_an_enveloped_loadstring_evaluates_its_message,
    test_an_enveloped_loadstring_reports_its_result,
    test_a_flat_loadstring_still_evaluates,
    test_an_enveloped_event_delivers_the_payload,
    test_a_flat_event_still_delivers_the_payload,
    test_an_enveloped_showmsg_uses_the_payload_message,
    test_non_table_data_falls_back_to_the_frame,
    test_init_frame_reads_a_method_style_get_uin,
    test_init_frame_reads_a_dot_style_get_uin,
    test_init_frame_survives_a_missing_account_manager,
    test_send_remote_event_emits_a_data_envelope,
    test_send_remote_event_rejects_bad_payloads_without_sending,
    test_a_load_without_a_transport_still_completes,
    test_a_missing_socket_never_raises,
    test_a_failed_start_can_start_again_once_a_socket_exists,
    test_a_normal_start_connects_and_reaches_open,
    test_reinjection_moves_the_socket_to_the_new_port,
    test_reinjection_with_the_same_endpoint_keeps_the_socket,
    test_reinjection_with_a_new_token_rebuilds_the_socket,
    test_reinjection_does_not_stack_the_chat_hook,
    test_enveloped_loadstring_send_dump_prints_the_value,
    test_dump_to_file_sends_a_result_envelope,
    test_a_ping_envelope_is_answered_with_the_same_id,
    test_a_dump_to_file_envelope_answers_with_the_same_id,
    test_data_callback_survives_hostile_input,
    test_state_callback_survives_hostile_input,
    test_sendprint_closure_survives_hostile_input,
    test_game_callbacks_survive_without_a_transport,
}
