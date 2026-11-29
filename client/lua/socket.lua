-- client/lua/socket.lua
--
-- Transport seam for the MWRC game client.
--
-- THIS IS THE DIRECT-CONNECT STUB. It opens one socket and forwards frames; it
-- has no retry, no backoff and no hello handshake. Todo 8 replaces the internals
-- with the connection state machine and must keep this constructor and these
-- method names, because client/Main.lua is wired to them:
--
--   local sock = M.new({
--       host = "127.0.0.1", port = 11455, token = "",
--       now = function() return 0 end,             -- seconds, injected clock
--       schedule = function(delay, fn) end,        -- one-shot timer, injected
--       send_raw = function(text) end,             -- frame sink (cjson'd batch)
--       on_state = function(state, fatal) end,     -- idle|connecting|open|closed
--   })
--   sock:set_transport({ open = fn(url) -> handle | nil, err, close = fn(handle) })
--   sock:connect()  sock:send(text)  sock:feed(text)  sock:is_open()  sock:disconnect()
--
-- The module never reads a wall clock and never schedules a frame callback: the
-- send queue is flushed inline, from the open transition, or from whatever
-- `schedule` the caller injected.

local M = {}

M.VERSION = "0.1.0-stub"

M.DEFAULTS = { host = "127.0.0.1", port = 11455, token = "" }

local genv = _G

local function default_transport()
    local mgr = genv and genv.LuaWebSocketMgr
    if not mgr then
        return nil
    end
    return {
        open = function(url)
            local handle = mgr:openLuaWebSocket(url)
            if not handle then return nil, "openLuaWebSocket returned nil" end
            return handle
        end,
        close = function(handle)
            mgr:closeLuaWebSocket(handle)
        end,
    }
end

function M.new(opts)
    opts = opts or {}

    local self = {
        host = opts.host or M.DEFAULTS.host,
        port = opts.port or M.DEFAULTS.port,
        token = opts.token or M.DEFAULTS.token,
        _now = opts.now,
        _schedule = opts.schedule,
        _send_raw = opts.send_raw,
        _on_state = opts.on_state,
        _transport = opts.transport or default_transport(),
        _state = "idle",
        _socket = nil,
        _queue = {},
        _fatal = false,
    }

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

    function self:set_transport(transport)
        self._transport = transport
    end

    local function set_state(state, fatal)
        if self._fatal and state ~= "closed" then return end
        self._state = state
        if fatal then self._fatal = true end
        if self._on_state then
            pcall(self._on_state, state, fatal == true)
        end
    end

    self.set_state = set_state

    function self:connect()
        if self._state == "open" or self._state == "connecting" then
            return self._state == "open"
        end
        if self._fatal then return false end
        if not self._transport or type(self._transport.open) ~= "function" then
            set_state("closed")
            return false
        end
        set_state("connecting")
        local handle, err = self._transport.open(self:url())
        if not handle then
            self._socket = nil
            set_state("closed")
            return false, err
        end
        self._socket = handle
        set_state("open")
        self:flush()
        return true
    end

    function self:flush()
        if not self:is_open() then return 0 end
        local sent = 0
        while #self._queue > 0 do
            local text = table.remove(self._queue, 1)
            if self._send_raw then
                local ok = pcall(self._send_raw, text)
                if not ok then break end
            elseif self._socket then
                local ok = pcall(function() self._socket:send(text, #text) end)
                if not ok then break end
            else
                break
            end
            sent = sent + 1
        end
        return sent
    end

    function self:send(text)
        if type(text) ~= "string" or text == "" then return false end
        if self:is_open() then
            if self._send_raw then
                return (pcall(self._send_raw, text))
            end
            return (pcall(function() self._socket:send(text, #text) end))
        end
        self._queue[#self._queue + 1] = text
        if #self._queue > 100 then
            table.remove(self._queue, 1)
        end
        return false
    end

    function self:pending()
        return #self._queue
    end

    function self:feed(text)
        return text
    end

    function self:on_socket_state(game_state)
        if game_state == 1 then
            if self._state ~= "open" then set_state("open") end
            self:flush()
        else
            self._socket = nil
            set_state("closed")
        end
        return true
    end

    function self:disconnect()
        if self._socket and self._transport and type(self._transport.close) == "function" then
            pcall(self._transport.close, self._socket)
        end
        self._socket = nil
        self._queue = {}
        set_state("closed")
        return true
    end

    return self
end

return M
