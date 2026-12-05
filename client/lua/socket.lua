-- client/lua/socket.lua
--
-- Connection state machine for the MWRC game client.
--
--   local sock = M.new({
--       host = "127.0.0.1", port = 11455, token = "",
--       now = function() return 0 end,             -- seconds, injected clock
--       schedule = function(delay, fn) end,        -- one-shot timer, injected
--       cancel = function(token) end,              -- drops a queued timer
--       send_raw = function(text) end,             -- frame sink (JSON envelope)
--       on_state = function(state, fatal) end,     -- idle|connecting|open|closed
--       on_message = function(text) end,           -- post-handshake frames
--       transport = { open = fn(url) -> handle|nil, err,
--                     close = fn(handle) },
--       random = function() return math.random() end,  -- jitter source
--       max_attempts = nil,                        -- nil = retry forever
--       handshake_timeout = 10,                    -- seconds
--   })
--   sock:connect()  sock:send(text)  sock:feed(text)  sock:is_open()  sock:disconnect()
--
-- States: idle -> connecting -> open -> closed. A closed connection retries
-- with exponential backoff min(30s, 0.5s * 2^n) and +/-20% jitter; the counter
-- resets on open and the retries stop after `max_attempts`. A handshake that
-- fails with PROTOCOL_MISMATCH or BAD_TOKEN is fatal and never retried.
--
-- `schedule(delay, fn)` must run `fn` once, no sooner than `delay` seconds. It
-- returns a truthy token when the callback was queued and a falsey value when
-- it could not be, in which case the caller falls back to running inline (or,
-- for a positive delay, stops instead of spinning). A token handed back to
-- `cancel` must never run its callback; without a `cancel` seam a disarmed
-- timer still fires and is ignored by generation check. The module never reads
-- a wall clock and never schedules on the frame callback: `threadpool:tick`
-- appends to `env.frame_callback` and `threadpool:update` replays that list
-- every frame, so a tick-scheduled flush would re-send the queue ~20 times a
-- second (see lua_injector/README.md and commit 8afe30f). The default scheduler
-- runs a zero delay through `threadpool:work`, a positive one through
-- `threadpool:delay(timeout, func)` (the real "after N seconds" timer), and
-- `threadpool:kick` to drop either.
--
-- Config precedence: explicit opts > _G.MWRC_CONFIG > _G.MWRC_DEFAULT_CONFIG >
-- the built-in 127.0.0.1:11455 with an empty token.

local M = {}

M.VERSION = "1.0.0"
M.PROTOCOL_VERSION = 1
M.DEFAULTS = { host = "127.0.0.1", port = 11455, token = "" }
M.BACKOFF_BASE = 0.5
M.BACKOFF_CAP = 30
M.BACKOFF_JITTER = 0.2
M.MAX_QUEUE = 100
M.HANDSHAKE_TIMEOUT = 10

local genv = _G
local type, tostring, tonumber, pcall = type, tostring, tonumber, pcall

local JSON_ESCAPES = {
    ['"'] = '\\"', ["\\"] = "\\\\", ["\b"] = "\\b", ["\f"] = "\\f",
    ["\n"] = "\\n", ["\r"] = "\\r", ["\t"] = "\\t",
}

local function json_escape(text)
    return (tostring(text):gsub('[%z\1-\31\\"]', function(c)
        return JSON_ESCAPES[c] or string.format("\\u%04x", string.byte(c))
    end))
end

-- Reads a string field from the server's envelope without a JSON parser. Only
-- the handshake is inspected this way, and only while connecting; everything
-- after that is forwarded to the caller's decoder untouched.
local function json_string_field(text, key)
    return text:match('"' .. key .. '"%s*:%s*"([^"%z\1-\31]*)"')
end

local function hello_frame(token)
    return '{"protocol":' .. tostring(M.PROTOCOL_VERSION)
        .. ',"type":"hello","data":{"token":"' .. json_escape(token or "") .. '"}}'
end

local function default_schedule()
    local pool = genv and genv.threadpool
    return function(delay, callback)
        if type(pool) ~= "table" or type(pool.work) ~= "function" then
            return false
        end
        if delay and delay > 0 then
            -- threadpool.wait is not a sleep: it yields the calling thread
            -- coroutine and returns at once when there is none or env.msec is
            -- unset (threadpool.lua:277,282), so putting it in front of the
            -- callback ran every retry immediately -- one dropped connection
            -- stormed reconnects. delay(timeout, func) is the real timer, and a
            -- scheduler without it must refuse the timer rather than run now.
            if type(pool.delay) ~= "function" then
                return false
            end
            local ok, token = pcall(pool.delay, pool, delay, callback)
            if not ok or token == false or token == nil then
                return false
            end
            return token
        end
        local ok, accepted = pcall(pool.work, pool, callback)
        return ok and accepted ~= false
    end
end

-- threadpool:kick removes a queued frame callback; a work callback that has
-- already started cannot be credited, which is what the `_timer_gen` check
-- covers.
local function default_cancel()
    local pool = genv and genv.threadpool
    return function(token)
        if type(pool) == "table" and type(pool.kick) == "function" then
            pcall(pool.kick, pool, token)
        end
    end
end

-- The game VM calls the two callbacks below directly, so an error raised inside a
-- handler would escape into the engine. Report it instead of letting a client bug
-- take the game down; this never throws, because it runs on the failure path.
local function log_client_error(where, err)
    local env = genv and genv.threadpool and genv.threadpool.env
    if type(env) == "table" and type(env.sendprint) == "function" then
        pcall(env.sendprint, "MWRC client error in " .. tostring(where) .. ": " .. tostring(err))
    end
end

local function default_transport()
    local mgr = genv and genv.LuaWebSocketMgr
    if not mgr then
        return nil
    end
    return {
        -- The game only finishes the websocket handshake after openLuaWebSocket
        -- returns, so the hello waits for the state callback instead of racing it.
        awaits_state = true,
        open = function(url)
            local handle = mgr:openLuaWebSocket(url)
            if not handle then
                return nil, "openLuaWebSocket returned nil"
            end
            pcall(function()
                if type(genv.MWRCWebSocket) == "table" then
                    genv.MWRCWebSocket.socket = handle
                end
            end)
            pcall(function()
                handle:setLuaCallback("MWRCWebSocketDataCallback")
                handle:setLuaStateCallback("MWRCWebSocketStateCallback")
            end)
            return handle
        end,
        close = function(handle)
            mgr:closeLuaWebSocket(handle)
        end,
        -- Main.lua publishes the socket before it is built, so these globals are
        -- the game's only way back into this instance.
        bind = function(on_data, on_state)
            genv.MWRCWebSocketDataCallback = function(_, data)
                local ok, result = pcall(on_data, data)
                if not ok then
                    log_client_error("data", result)
                    return nil
                end
                return result
            end
            genv.MWRCWebSocketStateCallback = function(_, state)
                local ok, result = pcall(on_state, state)
                if not ok then
                    log_client_error("state", result)
                    return nil
                end
                return result
            end
        end,
    }
end

-- Delay before retry number `attempt` (0-based). Jitter multiplies the base
-- before the cap, so the result stays inside [0.8, 1.2] of the exponential
-- term, is never larger than BACKOFF_CAP, and grows monotonically with
-- `attempt` for a fixed `random`. `random` must return [0, 1]; without one the
-- factor is 1.0.
function M.backoff(attempt, random)
    local n = tonumber(attempt) or 0
    if n < 0 then n = 0 end
    local roll = 0.5
    if type(random) == "function" then
        local ok, value = pcall(random)
        if ok and type(value) == "number" and value >= 0 and value <= 1 then
            roll = value
        end
    end
    local factor = 1 - M.BACKOFF_JITTER + 2 * M.BACKOFF_JITTER * roll
    local delay = M.BACKOFF_BASE * 2 ^ n * factor
    if delay > M.BACKOFF_CAP then
        delay = M.BACKOFF_CAP
    end
    return delay
end

function M.new(opts)
    opts = opts or {}

    local from_globals = type(genv.MWRC_CONFIG) == "table" and genv.MWRC_CONFIG or nil
    local from_defaults = type(genv.MWRC_DEFAULT_CONFIG) == "table" and genv.MWRC_DEFAULT_CONFIG or nil

    local function pick(key, fallback)
        if opts[key] ~= nil then return opts[key] end
        if from_globals and from_globals[key] ~= nil then return from_globals[key] end
        if from_defaults and from_defaults[key] ~= nil then return from_defaults[key] end
        return fallback
    end

    local self = {
        host = pick("host", M.DEFAULTS.host),
        port = pick("port", M.DEFAULTS.port),
        token = pick("token", M.DEFAULTS.token),
        max_attempts = pick("max_attempts", nil),
        handshake_timeout = pick("handshake_timeout", M.HANDSHAKE_TIMEOUT),
        _now = opts.now,
        _schedule = opts.schedule,
        _cancel = opts.cancel,
        _random = opts.random,
        _send_raw = opts.send_raw,
        _on_state = opts.on_state,
        _on_message = opts.on_message,
        _transport = opts.transport,
        _state = "idle",
        _socket = nil,
        _queue = {},
        _attempt = 0,
        _fatal = false,
        _exhausted = false,
        _stopped = false,
        _hello_sent = false,
        _flush_scheduled = false,
        _retry_scheduled = false,
        _timer_gen = 0,
        _flush_token = nil,
        _retry_token = nil,
        _timeout_token = nil,
        last_failure_at = nil,
    }

    if self._schedule == nil then
        self._schedule = default_schedule()
    end
    if self._cancel == nil then
        self._cancel = default_cancel()
    end

    local transport = self._transport
    if transport == nil then
        transport = default_transport()
        self._transport = transport
    end
    if transport and type(transport.bind) == "function" then
        pcall(transport.bind, function(data) return self:feed(data) end,
            function(state) return self:on_socket_state(state) end)
    end

    local function set_state(state, fatal)
        self._state = state
        if fatal then
            self._fatal = true
        end
        if type(self._on_state) == "function" then
            pcall(self._on_state, state, fatal == true)
        end
    end

    -- Invalidates every timer queued so far: a stale retry must never fire
    -- after a disconnect, an open, or a fatal handshake failure. The cancel
    -- seam removes them from the caller's scheduler as well.
    local function cancel_handle(token)
        if token ~= nil and token ~= false and type(self._cancel) == "function" then
            pcall(self._cancel, token)
        end
    end

    local function cancel_retry()
        local token = self._retry_token
        self._retry_token = nil
        self._retry_scheduled = false
        cancel_handle(token)
    end

    local function cancel_timeout()
        local token = self._timeout_token
        self._timeout_token = nil
        cancel_handle(token)
    end

    local function bump()
        self._timer_gen = self._timer_gen + 1
        cancel_retry()
        cancel_timeout()
        return self._timer_gen
    end

    local function now_value()
        if type(self._now) == "function" then
            local ok, value = pcall(self._now)
            if ok and type(value) == "number" then
                return value
            end
        end
        return nil
    end

    local function close_transport()
        local socket = self._socket
        self._socket = nil
        self._hello_sent = false
        if socket and self._transport and type(self._transport.close) == "function" then
            pcall(self._transport.close, socket)
        end
    end

    -- The game reports a closed socket from inside WebSocket::onConnectionClosed,
    -- and that same call uses the handle once more after the state callback returns
    -- (libengine.dll+0x7BE5C3 then +0x7BE704). closeLuaWebSocket frees the handle and
    -- the engine WebSocket running that call, so freeing it from the callback is a
    -- use-after-free that kills the game on every dropped connection. Drop the
    -- reference now and let a later frame do the freeing.
    local pending_close = {}
    local function flush_pending_close()
        local list = pending_close
        pending_close = {}
        for i = 1, #list do
            local ok, err = pcall(list[i])
            if not ok then
                log_client_error("close", err)
            end
        end
    end

    -- threadpool.work resumes a coroutine inline (threadpool.lua:229 -> new_thread
    -- resume), so scheduling through it still frees the handle inside the game's
    -- close callback. threadpool.delay appends to env.timer_list, which
    -- check_timeout drains on a later frame and then removes (threadpool.lua:390,
    -- 446-486), so that is the only channel that really leaves this callback.
    local function after_frame(callback)
        local pool = genv and genv.threadpool
        if type(pool) ~= "table" or type(pool.delay) ~= "function" then
            return false
        end
        local ok, seq = pcall(pool.delay, pool, 0.01, callback)
        return ok and seq ~= nil and seq ~= false
    end

    local function retire_transport()
        local socket = self._socket
        self._socket = nil
        self._hello_sent = false
        local transport = self._transport
        if not socket or not transport or type(transport.close) ~= "function" then
            return
        end
        -- Each open news a fresh handle (libminibaseengine's openLuaWebSocket), so
        -- an entry queued earlier can only free a handle the client let go of.
        pending_close[#pending_close + 1] = function()
            pcall(transport.close, socket)
        end
        if after_frame(flush_pending_close) then
            return
        end
        -- No delayed-timer channel: keep the entry queued. The next open drains it,
        -- and freeing it here is exactly the use-after-free that killed the game.
    end

    local function raw_write(text)
        if type(self._send_raw) == "function" then
            local ok, accepted = pcall(self._send_raw, text)
            return ok and accepted ~= false
        end
        local socket = self._socket
        if not socket then
            return false
        end
        -- The engine's send() reports refusal with `false`; ignoring it marked a
        -- dropped frame as sent and there was no retry.
        local ok, accepted = pcall(function()
            return socket:send(text, #text)
        end)
        return ok and accepted ~= false
    end

    local function request_flush()
        if #self._queue == 0 or self._flush_scheduled or self._state ~= "open" then
            return
        end
        self._flush_scheduled = true
        local token
        token = self._schedule(0, function()
            if not self._flush_scheduled then
                return
            end
            if self._flush_token == token then
                self._flush_token = nil
            end
            self:flush()
        end)
        if not token then
            self:flush()
        else
            self._flush_token = token
        end
    end

    local function send_hello()
        if self._hello_sent then
            return false
        end
        -- Set before writing: a failing write must stay retryable, a recursive
        -- state callback must not send the hello twice.
        self._hello_sent = true
        local written = raw_write(hello_frame(self.token))
        if not written then
            self._hello_sent = false
        end
        return written
    end

    local function fail(reason)
        self._attempt = self._attempt + 1
        self.last_failure_at = now_value()
        set_state("closed")
        self:_schedule_retry()
        return false, reason
    end

    function self:url()
        return "ws://" .. tostring(self.host) .. ":" .. tostring(self.port)
    end
    function self:state()
        return self._state
    end

    function self:is_open()
        return self._state == "open"
    end

    function self:is_fatal()
        return self._fatal
    end

    function self:is_exhausted()
        return self._exhausted
    end

    function self:attempts()
        return self._attempt
    end

    function self:pending()
        return #self._queue
    end

    function self:set_transport(new_transport)
        close_transport()
        self._transport = new_transport
        return true
    end

    self.set_state = set_state

    function self:_send_hello()
        return send_hello()
    end

    function self:_fail(reason)
        return fail(reason)
    end

    function self:_schedule_retry()
        if self._stopped or self._exhausted then
            return false, "stopped"
        end
        local limit = tonumber(self.max_attempts)
        if limit and self._attempt >= limit then
            self._exhausted = true
            self._retry_scheduled = false
            return false, "max_attempts exhausted"
        end
        local index = self._attempt - 1
        if index < 0 then
            index = 0
        end
        local delay = M.backoff(index, self._random)
        local gen = bump()
        self._retry_scheduled = true
        local token
        token = self._schedule(delay, function()
            if self._timer_gen ~= gen then
                return
            end
            if self._retry_token == token then
                self._retry_token = nil
            end
            self._retry_scheduled = false
            if self._fatal or self._stopped or self._exhausted then
                return
            end
            if self._state == "open" or self._state == "connecting" then
                return
            end
            self:_try()
        end)
        if not token then
            -- Never spin: a retry that cannot be delayed is not a retry.
            self._retry_scheduled = false
            self._exhausted = true
            return false, "no scheduler for a delayed retry"
        end
        self._retry_token = token
        return true, delay
    end

    function self:_arm_handshake_timeout()
        local timeout = tonumber(self.handshake_timeout)
        cancel_timeout()
        if not timeout or timeout <= 0 then
            return false
        end
        local gen = self._timer_gen
        local token
        token = self._schedule(timeout, function()
            if self._timer_gen ~= gen or self._state ~= "connecting" then
                return
            end
            if self._timeout_token == token then
                self._timeout_token = nil
            end
            close_transport()
            fail("handshake timeout")
        end)
        if token then
            self._timeout_token = token
        end
        return token and true or false
    end

    function self:_opened()
        if self._state ~= "connecting" then
            return false
        end
        self._attempt = 0
        self._hello_sent = false
        bump()
        set_state("open")
        request_flush()
        return true
    end

    function self:_fatal_close(code)
        close_transport()
        bump()
        self._attempt = self._attempt + 1
        self.last_failure_at = now_value()
        set_state("closed", true)
        return false, code
    end

    function self:_try()
        if self._fatal or self._stopped or self._exhausted then
            return false, "not retrying"
        end
        local transport = self._transport
        if not transport or type(transport.open) ~= "function" then
            self._socket = nil
            self._stopped = true
            set_state("closed")
            return false, "no transport"
        end
        -- Handles dropped by an earlier connection are freed here: this runs
        -- outside the game's close callback, which is the only place the free
        -- is unsafe, and every open has already newed a fresh handle.
        flush_pending_close()
        set_state("connecting")
        local handle, err = transport.open(self:url())
        if not handle then
            self._socket = nil
            return fail(err or "connect failed")
        end
        self._socket = handle
        if not transport.awaits_state then
            send_hello()
        elseif type(handle.getState) == "function" then
            -- The game reports the handshake state synchronously here as well as
            -- through the callback; the legacy client relied on this read, so a
            -- callback that never arrives must not hold the hello back.
            local ready = false
            pcall(function() ready = handle:getState() == 1 end)
            if ready then
                self:on_socket_state(1)
            end
        end
        self:_arm_handshake_timeout()
        return true
    end

    function self:connect()
        if self._fatal then
            return false, "fatal handshake failure"
        end
        if self._exhausted then
            return false, "max_attempts exhausted"
        end
        if self._state == "open" then
            return true
        end
        if self._state == "connecting" then
            return false, "already connecting"
        end
        self._stopped = false
        bump()
        return self:_try()
    end

    function self:flush()
        self._flush_scheduled = false
        self._flush_token = nil
        if self._state ~= "open" or #self._queue == 0 then
            return 0
        end
        local queue = self._queue
        self._queue = {}
        local sent, failed_at = 0, nil
        for i = 1, #queue do
            if raw_write(queue[i]) then
                sent = sent + 1
            else
                failed_at = i
                break
            end
        end
        if failed_at then
            local rest = {}
            for i = failed_at, #queue do
                rest[#rest + 1] = queue[i]
            end
            for i = 1, #self._queue do
                rest[#rest + 1] = self._queue[i]
            end
            self._queue = rest
        end
        return sent
    end

    function self:send(text)
        if type(text) ~= "string" or text == "" then
            return false
        end
        self._queue[#self._queue + 1] = text
        while #self._queue > M.MAX_QUEUE do
            table.remove(self._queue, 1)
        end
        if self._state == "open" then
            request_flush()
            return true
        end
        return false
    end

    function self:feed(text)
        if type(text) ~= "string" or text == "" then
            return nil
        end
        if self._state == "connecting" and text:sub(1, 1) == "{" then
            local kind = json_string_field(text, "type")
            if kind == "hello_ok" then
                self:_opened()
                return nil
            elseif kind == "error" then
                local code = json_string_field(text, "code") or ""
                if code == "PROTOCOL_MISMATCH" or code == "BAD_TOKEN" then
                    self:_fatal_close(code)
                    return nil
                end
            end
        end
        if type(self._on_message) == "function" then
            pcall(self._on_message, text)
        else
            local sink = genv.MWRCWebSocket
            if type(sink) == "table" and type(sink.recv) == "function" then
                pcall(sink.recv, sink, self._socket, text)
            end
        end
        return text
    end

    function self:on_socket_state(game_state)
        if game_state == 1 then
            if self._state == "open" then
                return true
            end
            if self._retry_scheduled then
                -- A backoff retry owns the next attempt; a late state signal for
                -- the previous socket must not shorten the floor.
                return false
            end
            if self._state ~= "connecting" then
                if self._fatal or self._stopped or self._exhausted then
                    return false
                end
                bump()
                set_state("connecting")
                self:_arm_handshake_timeout()
            end
            send_hello()
            return true
        end
        if self._state == "idle" then
            return true
        end
        if self._state == "closed" then
            retire_transport()
            return true
        end
        retire_transport()
        if self._fatal or self._stopped then
            set_state("closed")
            return false
        end
        fail("socket closed")
        return true
    end

    function self:disconnect()
        self._stopped = true
        close_transport()
        self._queue = {}
        self._flush_scheduled = false
        cancel_handle(self._flush_token)
        self._flush_token = nil
        bump()
        set_state("closed")
        return true
    end

    return self
end

return M
