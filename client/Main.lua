-- client/Main.lua
--
-- Wiring for the MWRC game client. tools/build_client.py concatenates this file
-- after client/lua/{serialize,socket,events,pluginmgr}.lua and binds those four
-- modules to the locals `serialize`, `socket`, `events` and `pluginmgr`; the
-- file is also syntax-checked on its own, where they are plain globals.
--
-- It publishes:
--   _G.MWRCClient      rawLoadstring, dump, dump_to_file, pluginMgr, eventMgr,
--                      sendRemoteEvent, start()
--   _G.MWRCWebSocket   send/sendPrint/sendPrintWithTag/connect/disconnect
--   _G.MWRC            loadstring (the native loader, never the 1.61 policy one)
--
-- The send loop never schedules itself on the frame callback. A threadpool
-- tick only appends to env.frame_callback and threadpool:update replays that
-- list every frame, so a tick-scheduled flush would re-send the queue ~20 times
-- a second (see lua_injector/README.md and commit 8afe30f). Flushing happens
-- inline on emit, on the socket's open transition, and from threadpool.work
-- when that one-shot worker is available.

local genv = _G
local type, tostring, select, pcall = type, tostring, select, pcall
local tinsert, tremove, tconcat = table.insert, table.remove, table.concat

if type(serialize) ~= "table" then serialize = assert(genv.serialize, "serialize module missing from the bundle") end
if type(socket) ~= "table" then socket = assert(genv.socket, "socket module missing from the bundle") end
if type(events) ~= "table" then events = assert(genv.events, "events module missing from the bundle") end
if type(pluginmgr) ~= "table" then pluginmgr = assert(genv.pluginmgr, "pluginmgr module missing from the bundle") end

local function pick_raw_loadstring()
    local found = {}
    pcall(function() found[#found + 1] = genv.MWRC.loadstring end)
    pcall(function() found[#found + 1] = genv.SecurityMgr.native.loadstring end)
    for index = 1, #found do
        if type(found[index]) == "function" then
            return found[index]
        end
    end
    return genv.loadstring
end

local native_loadstring = pick_raw_loadstring()

local has_cjson, cjson = pcall(function() return genv.require("cjson") end)
if not has_cjson or type(cjson) ~= "table" then cjson = nil end

local JSON_ESCAPES = {
    ['"'] = '\\"', ["\\"] = "\\\\", ["\b"] = "\\b", ["\f"] = "\\f",
    ["\n"] = "\\n", ["\r"] = "\\r", ["\t"] = "\\t",
}

local function json_quote(s)
    local out = s:gsub('[%z\1-\31\\"]', function(c)
        return JSON_ESCAPES[c] or string.format("\\u%04x", string.byte(c))
    end)
    return '"' .. out .. '"'
end

local function fallback_encode(value)
    local t = type(value)
    if t == "nil" then return "null" end
    if t == "boolean" then return value and "true" or "false" end
    if t == "number" then
        if value ~= value or value == math.huge or value == -math.huge then return "null" end
        return string.format("%.14g", value)
    end
    if t == "string" then return json_quote(value) end
    if t ~= "table" then return "null" end
    local is_array = #value > 0
    local parts = {}
    if is_array then
        for i = 1, #value do parts[i] = fallback_encode(value[i]) end
        return "[" .. tconcat(parts, ",") .. "]"
    end
    for k, v in pairs(value) do
        parts[#parts + 1] = json_quote(tostring(k)) .. ":" .. fallback_encode(v)
    end
    table.sort(parts)
    return "{" .. tconcat(parts, ",") .. "}"
end

local function encode(value)
    if cjson then
        local ok, text = pcall(cjson.encode, value)
        if ok then return text end
    end
    return fallback_encode(value)
end

local cfg = genv.MWRC_CONFIG or genv.MWRC_DEFAULT_CONFIG or {}

-- A re-injected bundle must talk to the endpoint in the NEW config. Reusing the
-- existing socket kept the old host/port/token forever, and start() returned early
-- on `started`, so changing the port or token and injecting again silently left the
-- client retrying the previous address until the game was restarted.
local function endpoint_of(source)
    source = source or {}
    return tostring(source.host) .. ":" .. tostring(source.port) .. "#" .. tostring(source.token)
end

local wanted_endpoint = endpoint_of(cfg)

local MWRCClient = genv.MWRCClient or {}
genv.MWRCClient = MWRCClient

local websocket = genv.MWRCWebSocket or {}
genv.MWRCWebSocket = websocket

MWRCClient.rawLoadstring = native_loadstring
MWRCClient.eventMgr = MWRCClient.eventMgr or events.new()
MWRCClient.pluginMgr = MWRCClient.pluginMgr or pluginmgr.new({
    load = native_loadstring,
    notify = function(tag, message, level)
        return websocket:sendPrintWithTag(tag, message, level)
    end,
})
MWRCClient.dump = function(value, opts)
    return serialize.dump(value, opts)
end
MWRCClient.dump_to_file = function(value, path, opts)
    return serialize.dump_to_file(value, path, opts)
end

local pending = {}

-- One cap for both queues: Main.lua's outgoing batch and socket.lua's send queue
-- used to each keep 100, so a burst could be dropped by two different policies.
local MAX_PENDING = 100
-- Keep the batch under the server's default max_message_bytes (1 MiB) with room for
-- the array brackets and JSON overhead, so a burst is split instead of refused.
local MAX_BATCH_BYTES = 512 * 1024
-- The game's libwebsockets service drains at most 4 KiB per LuaWebSockettick, so a
-- 600 KiB LoadPlugin would take several seconds at the game's own tick rate. Pump
-- extra ticks per frame from the threadpool frame callback instead.
local PUMP_TICKS_PER_FRAME = 16

local function flush()
    if #pending == 0 then return 0 end
    if not websocket.sock or not websocket.sock:is_open() then return 0 end
    local sent = 0
    while #pending > 0 do
        local parts = {}
        local size = 2
        while #pending > 0 do
            local frame = pending[1]
            local extra = #frame + (#parts > 0 and 1 or 0)
            if #parts > 0 and size + extra > MAX_BATCH_BYTES then break end
            parts[#parts + 1] = frame
            size = size + extra
            tremove(pending, 1)
        end
        local batch = "[" .. tconcat(parts, ",") .. "]"
        if not websocket.sock:send(batch) then
            for i = #parts, 1, -1 do tinsert(pending, 1, parts[i]) end
            break
        end
        sent = sent + 1
    end
    return sent
end

-- The server puts a full envelope on the wire: {protocol, type, data}. The
-- published client still sends flat frames (type and the payload side by side),
-- so a downlink may arrive either way during migration. `type` always stays on
-- the frame; everything below it reads from the unwrapped payload, and handlers
-- are given that payload rather than the envelope. A frame with no `data`, or a
-- `data` that is not a table, is handled exactly like a flat frame.
local function unwrap(data)
    local payload = data.data
    if type(payload) ~= "table" then
        return data
    end
    -- The envelope carries the correlation id beside data; a handler that only sees
    -- the payload cannot answer a request (ping/pong, dump_result), so it rides in
    -- the payload as well without overwriting a field the client already sends.
    if payload.id == nil and data.id ~= nil then
        payload.id = data.id
    end
    return payload
end

-- AccountManager is method-style in the shipped game (getUin = function(self)),
-- while older injected scripts called it with a dot. Try both so a uin is
-- reported in either environment instead of raising out of the handler.
local function account_uin()
    local account = genv.AccountManager
    if type(account) ~= "table" or type(account.getUin) ~= "function" then
        return nil
    end
    local ok, uin = pcall(account.getUin, account)
    if ok then
        return uin
    end
    ok, uin = pcall(account.getUin)
    if ok then
        return uin
    end
    return nil
end

-- Report a client-side fault instead of raising it into the game VM. This is
-- the failure path below, so it never throws itself.
local function report(where, err)
    local env = genv.threadpool and genv.threadpool.env
    if type(env) == "table" and type(env.sendprint) == "function" then
        pcall(env.sendprint, "MWRC client error in " .. tostring(where) .. ": " .. tostring(err))
    end
end

-- Long dumps travel as `print` chunks, the same envelope the game's own output
-- uses, so the server reassembles them with one code path. A single short dump
-- stays one unchunked frame.
local DUMP_CHUNK_BYTES = 4000

local function send_dump_text(text)
    local total = 1
    if #text > DUMP_CHUNK_BYTES then
        total = math.ceil(#text / DUMP_CHUNK_BYTES)
    end
    if total == 1 then
        websocket:sendPrintWithTag("dump", text, "info")
        return
    end
    for index = 0, total - 1 do
        local part = text:sub(index * DUMP_CHUNK_BYTES + 1, (index + 1) * DUMP_CHUNK_BYTES)
        websocket:send(encode({
            type = "print",
            tag = "dump",
            level = "info",
            message = part,
            chunk = { index = index, total = total },
        }))
    end
end

-- Called from a /dump loadstring chunk; the value is already evaluated there so
-- a failing expression is reported without a second round trip.
function MWRCClient.send_dump(value, opts)
    send_dump_text(serialize.dump(value, opts))
end

local function evaluate(expression)
    if type(expression) ~= "string" or expression == "" then
        return false, "empty expression"
    end
    local compiled, chunk = pcall(native_loadstring, "return " .. expression)
    if not compiled or type(chunk) ~= "function" then
        compiled, chunk = pcall(native_loadstring, expression)
    end
    if not compiled or type(chunk) ~= "function" then
        return false, tostring(chunk)
    end
    return pcall(chunk)
end

function handle_dump_to_file(payload)
    local path = payload.path
    local ok, value = evaluate(payload.expr)
    if not ok then
        websocket:send(encode({
            type = "dump_result",
            id = payload.id,
            data = { ok = false, path = path, err = "dump error: " .. tostring(value) },
        }))
        return
    end
    local written, err, bytes = MWRCClient.dump_to_file(value, path, {
        max_depth = tonumber(payload.max_depth) or 4,
    })
    local result
    if written ~= nil then
        result = { ok = true, path = written, bytes = bytes or 0 }
    else
        result = { ok = false, path = path, err = tostring(err) }
    end
    websocket:send(encode({ type = "dump_result", id = payload.id, data = result }))
end

-- Built at load, and again by connect() for a client whose earlier attempt left
-- no socket behind (injected before the server was up), so that client is not
-- stuck sockless for the rest of the session. Without the game's websocket
-- manager socket.new can only produce a socket that stops itself for good on
-- its first connect(), so this reports instead of caching one of those.
local function build_sock()
    if type(genv.LuaWebSocketMgr) ~= "table" then
        return nil, "no websocket transport"
    end
    local built = socket.new({
        host = cfg.host,
        port = cfg.port,
        token = cfg.token,
        on_state = function(state, fatal)
            websocket.status = (state == "open")
            if state == "open" then
                tinsert(pending, 1, encode({ type = "init", uin = account_uin() }))
                flush()
            end
            MWRCClient.eventMgr:triggerEvent("__state", { type = "__state", state = state, fatal = fatal == true })
        end,
    })
    built.endpoint = wanted_endpoint
    return built
end

-- A re-injection with a different endpoint must drop the old transport rather
-- than leak it, and must let start() re-arm; `websocket` is `genv.MWRCWebSocket`
-- itself, so the old socket has to be captured before it is cleared.
local stale = websocket.sock
if stale ~= nil and stale.endpoint ~= wanted_endpoint then
    websocket.sock = nil
    pcall(function() stale:disconnect() end)
    MWRCClient.started = nil
end

-- genv.MWRCWebSocket is published above, before this runs, so a client loaded
-- with no transport is published with `sock` nil rather than aborted halfway.
-- Every method below tolerates that, and connect() builds a socket once a
-- transport exists.
websocket.sock = websocket.sock or build_sock()

function websocket:send(data)
    if type(data) ~= "string" then
        data = encode(data)
    end
    tinsert(pending, data)
    if #pending > MAX_PENDING then
        for _ = 1, #pending - MAX_PENDING do tremove(pending, 1) end
    end
    -- The frame is queued either way; without a socket it waits for connect().
    if self.sock == nil then return false end
    flush()
    return true
end

function websocket:sendPrint(input, level)
    return self:sendPrintWithTag("Print", input, level)
end

function websocket:sendPrintWithTag(tag, input, level)
    return self:send(encode({
        type = "print",
        message = input or "Empty message",
        level = level or "info",
        tag = tag or "Print",
    }))
end

function websocket:connect()
    -- A missing socket must never raise into the game VM: injecting before the server
    -- exists, or a transport that failed to build, leaves self.sock nil and this is
    -- the first thing start() calls.
    local sock = self.sock
    if sock == nil then
        local ok, built = pcall(build_sock)
        if not ok or type(built) ~= "table" then
            report("connect", ok and "no websocket transport" or built)
            return false
        end
        self.sock = built
        sock = built
    end
    return sock:connect()
end

function websocket:disconnect()
    if self.sock == nil then
        return false
    end
    return self.sock:disconnect()
end

function websocket:recv(_socket, data)
    local was_inbound = MWRCClient._inbound
    MWRCClient._inbound = true
    local ok, result = pcall(function()
        local decoded_ok, decoded = pcall(cjson and cjson.decode or function() return nil end, data)
        if decoded_ok and decoded == nil then
            return nil
        elseif not decoded_ok then
            return nil
        end
        local messages = decoded
        if type(messages) ~= "table" then return nil end
        if messages.type then messages = { messages } end
        for i = 1, #messages do
            MWRCClient:onMessage(messages[i])
        end
        return true
    end)
    MWRCClient._inbound = was_inbound
    if not ok then
        report("recv", result)
        return nil
    end
    return result
end

function websocket:onStateChange(state)
    if self.sock == nil then return false end
    return self.sock:on_socket_state(state)
end

function MWRCClient:onMessage(data)
    if type(data) ~= "table" then return false end
    local kind = data.type
    local payload = unwrap(data)
    if kind == "showmsg" then
        if type(genv.ChatContentFrameEvent) == "function" then
            pcall(genv.ChatContentFrameEvent, {}, 1, "", payload.message, false,
                { src_uin = account_uin() })
        end
    elseif kind == "loadstring" then
        local compiled, chunk, reason = pcall(native_loadstring, payload.message)
        if compiled and type(chunk) == "function" then
            local results = { pcall(chunk) }
            if not payload.noprint then
                websocket:sendPrint(serialize.dump(results, { mode = "indent", max_depth = 6 }))
            end
        else
            websocket:sendPrint(serialize.dump({ false, compiled and reason or chunk }, { mode = "indent", max_depth = 6 }))
        end
    elseif kind == "dump_to_file" then
        handle_dump_to_file(payload)
    end
    local called, err = self.eventMgr:triggerEvent(kind, payload)
    if err ~= nil then
        websocket:sendPrintWithTag("EventMgr", tostring(err), "error")
    end
    return called
end

-- Plugin uplink in the shape docs/PROTOCOL.md defines, so the server's strict
-- Envelope accepts any plugin-private type without an allowlist entry. The
-- caller's table is copied rather than referenced: a caller that reuses its
-- table must not be able to alter a frame that was already queued.
function MWRCClient:sendRemoteEvent(eventtype, data)
    if type(data) ~= "table" then
        return false, "data must be table"
    elseif data.type then
        return false, "data must not contain type"
    end
    local copy = {}
    for k, v in pairs(data) do copy[k] = v end
    genv.MWRCWebSocket:send(encode({ type = eventtype, data = copy }))
    return true
end

MWRCClient.eventMgr:addEvent("LoadPlugin", function(e)
    return genv.MWRCClient.pluginMgr:loadPlugin(e.scriptstr, e.name, e.plugin_path)
end)
MWRCClient.eventMgr:addEvent("UnloadPlugin", function(e)
    return genv.MWRCClient.pluginMgr:unloadPlugin(e.name)
end)
MWRCClient.eventMgr:addEvent("EnablePlugin", function(e)
    return genv.MWRCClient.pluginMgr:enablePlugin(e.name)
end)
MWRCClient.eventMgr:addEvent("DisablePlugin", function(e)
    return genv.MWRCClient.pluginMgr:disablePlugin(e.name)
end)
MWRCClient.eventMgr:addEvent("ListPlugins", function()
    return genv.MWRCWebSocket:send(encode({
        type = "ListPlugins",
        data = { plugins = genv.MWRCClient.pluginMgr.plugins },
    }))
end)

-- The server pings on a timer; answering is what turns a silent stall into a
-- visible latency (and a readable "no answer" warning) instead of a dead socket.
MWRCClient.eventMgr:addEvent("ping", function(payload)
    return genv.MWRCWebSocket:send(encode({
        type = "pong",
        id = payload.id,
        data = { seq = payload.seq },
    }))
end)

local function install_chat_hook()
    local env = genv.threadpool and genv.threadpool.env
    if env and not rawget(env, "ChatContentFrameEvent") then
        rawset(env, "ChatContentFrameEvent", genv.ChatContentFrameEvent)
    end
    -- A re-injection with a different endpoint loads this file again in the same
    -- process, and threadpool.env is what survives that. Remembering the original
    -- there makes the second load re-wrap the game's own function instead of the
    -- wrapper it just installed, which stacked one report per injection.
    local store = type(env) == "table" and env or genv
    local original = rawget(store, "__MWRC_CHAT_HOOK_ORIGINAL")
    if type(original) ~= "function" then
        original = genv.ChatContentFrameEvent
    end
    if type(original) ~= "function" then return false end
    rawset(store, "__MWRC_CHAT_HOOK_ORIGINAL", original)

    genv.ChatContentFrameEvent = function(...)
        pcall(function(...)
            genv.MWRCWebSocket:connect()
            local args = { ... }
            local message = args[4]
            local sender = args[3]
            local src = args[6] and args[6].src_uin or 0
            if sender == nil or sender == "" then
                if src == 0 then
                    sender = "System"
                else
                    sender = genv.AccountManager and genv.AccountManager:getNickName() or ""
                end
            end
            genv.MWRCWebSocket:send(encode({
                type = "chat",
                uin = src,
                playername = sender,
                message = message,
                msgtype = args[2],
            }))
        end, ...)
        return original(...)
    end
    return true
end

local function install_tick_pump()
    local pool = genv.threadpool
    local mgr = genv.LuaWebSocketMgr
    if type(pool) ~= "table" or type(pool.tick) ~= "function" then return false end
    if type(mgr) ~= "table" or type(mgr.LuaWebSockettick) ~= "function" then return false end
    local store = type(pool.env) == "table" and pool.env or genv
    local previous = rawget(store, "__MWRC_PUMP_TOKEN")
    if previous ~= nil and type(pool.kick) == "function" then
        pcall(pool.kick, pool, previous)
    end
    local function pump()
        if MWRCClient._pumping or MWRCClient._inbound then return end
        local sock = websocket.sock
        if sock == nil or not sock:is_open() then return end
        MWRCClient._pumping = true
        for _ = 1, PUMP_TICKS_PER_FRAME do
            local ok = pcall(mgr.LuaWebSockettick, mgr)
            if not ok then break end
        end
        MWRCClient._pumping = false
    end
    local ok, token = pcall(pool.tick, pool, pump)
    if ok and token ~= nil and token ~= false then
        rawset(store, "__MWRC_PUMP_TOKEN", token)
        return true
    end
    return false
end

function MWRCClient:start()
    if self.started then return true end
    -- connect() builds the socket when an earlier attempt left none behind, and
    -- start only earns `started` once that call succeeded, so a start that fails
    -- while the server is down stays retryable instead of latching forever.
    local ok, connected = pcall(function() return genv.MWRCWebSocket:connect() end)
    if not ok then
        report("start", connected)
        return false
    end
    if not connected then return false end
    self.started = true
    install_tick_pump()
    install_chat_hook()
    if genv.threadpool and genv.threadpool.env then
        rawset(genv.threadpool.env, "sendprint", function(input, level)
            -- The game calls this asynchronously, so it must not raise either.
            local ws = genv.MWRCWebSocket
            if ws == nil or ws.sock == nil then
                return false
            end
            return ws:sendPrint(input, level)
        end)
    end
    return true
end

local mwrc = genv.MWRC
if type(mwrc) ~= "table" then
    mwrc = {}
    genv.MWRC = mwrc
end
if type(mwrc.loadstring) ~= "function" then
    mwrc.loadstring = native_loadstring
end

genv.MWRCClient = MWRCClient
genv.MWRCWebSocket = websocket
genv.MWRCLoaded = true

install_tick_pump()

if genv.AccountManager and type(genv.ChatContentFrameEvent) == "function" then
    MWRCClient:start()
elseif genv.threadpool and type(genv.threadpool.work) == "function" then
    local ok = pcall(genv.threadpool.work, genv.threadpool, function() return MWRCClient:start() end)
    if not ok then MWRCClient:start() end
else
    MWRCClient:start()
end
