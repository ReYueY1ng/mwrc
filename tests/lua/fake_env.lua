-- tests/lua/fake_env.lua
--
-- The game environment the client modules expect, as documented stubs, so no
-- suite needs a live game: `threadpool`, `LuaWebSocketMgr`, `AccountManager`,
-- `ChatContentFrameEvent` and `cjson`.
--
--   local F = assert(loadfile(DIR .. "/fake_env.lua"))()
--   local game = F.install()
--   ... -- _G.threadpool, _G.LuaWebSocketMgr, ... are now the stubs
--   game.uninstall()
--
-- The threadpool semantics are copied verbatim from
-- lua_injector/tests/host_setup.lua, which mirrors the game's own
-- luascript/threadpool.lua. Two of them matter for correctness:
--
--   threadpool:work(fn, ...)   runs fn exactly once, right now.
--   threadpool:tick(fn, ...)   appends to env.frame_callback, and
--   threadpool:update()        replays EVERY appended callback on EVERY frame
--                              and never removes it.
--
-- That replay is why scheduling a one-shot flush on `tick` re-sends the queue
-- about 20 times a second (commit 8afe30f), so the suites assert `work` runs
-- once and `tick` keeps replaying rather than trusting the module names.
--
-- There is no wall clock here on purpose: `threadpool:update()` is the frame
-- clock (env.c, env.msec), so a suite cannot reach real time and a fake clock
-- cannot be bypassed.

local F = {}

F.VERSION = "1.0.0"
F.FRAME_MS = 50

local IDLING, PROCESSING = 0, 1

local function new_thread(env, id)
    local co = coroutine.create(function()
        while true do
            coroutine.yield()
        end
    end)
    local thread = {
        co = co,
        id = id,
        status = IDLING,
        resume = function(self, ...)
            local ok, err = coroutine.resume(self.co, ...)
            if not ok then
                error(err, 0)
            end
            return true
        end,
    }
    coroutine.resume(co)
    env.threadid2thread[id] = thread
    env.free_thread_stack_len = env.free_thread_stack_len + 1
    env.free_thread_stack[env.free_thread_stack_len] = thread
    return thread
end

local function new_threadpool(prints)
    local env = {
        c = 0,
        msec = 0,
        sec = 0,
        seed = 0,
        free_thread_stack_len = 0,
        free_thread_stack = {},
        working_thread = {},
        frame_callback = {},
        threadid2thread = {},
        threadid_idx = 1,
        timer_list = {},
        eid2tid = {},
    }

    local function record(tag, message, level)
        prints[#prints + 1] = { tag = tag, message = message, level = level }
    end

    env.sendprint = function(input, level)
        record("Print", input, level)
    end
    env.sendPrint = function(input, level)
        record("Print", input, level)
    end
    env.sendPrintWithTag = function(tag, input, level)
        record(tag, input, level)
    end

    local threadpool = {
        env = env,
        status = { IDLING = IDLING, PROCESSING = PROCESSING },
    }

    function threadpool:add_thread(num)
        for _ = 1, num do
            new_thread(env, env.threadid_idx)
            env.threadid_idx = env.threadid_idx + 1
        end
    end

    function threadpool:work(func, ...)
        if type(func) ~= "function" then return false, "not a func" end
        if env.free_thread_stack_len == 0 then self:add_thread(1) end
        local thread = env.free_thread_stack[env.free_thread_stack_len]
        if not thread or thread.status ~= IDLING then return false, "no free thread" end
        env.free_thread_stack_len = env.free_thread_stack_len - 1
        thread.status = PROCESSING
        env.working_thread[#env.working_thread + 1] = thread
        local ok, err = pcall(func, ...)
        thread.status = IDLING
        env.free_thread_stack_len = env.free_thread_stack_len + 1
        env.free_thread_stack[env.free_thread_stack_len] = thread
        if not ok then return false, err end
        return true
    end

    function threadpool:tick(func, ...)
        env.seed = env.seed + 1
        local seq = env.seed
        env.frame_callback[#env.frame_callback + 1] = { seq, func, ... }
        return seq
    end

    function threadpool:kick(seq)
        for i = #env.frame_callback, 1, -1 do
            if env.frame_callback[i][1] == seq then
                table.remove(env.frame_callback, i)
                return true
            end
        end
        return false
    end

    function threadpool:update()
        env.c = env.c + 1
        env.msec = env.msec + F.FRAME_MS
        env.sec = math.floor(env.msec / 1000)
        local callbacks = env.frame_callback
        for i = 1, #callbacks do
            callbacks[i][2](env.c)
        end
    end

    function threadpool:frames()
        return env.c
    end

    function threadpool:elapsed()
        return env.msec / 1000
    end

    return threadpool
end

local function new_websocket(frames, sockets)
    local mgr = { opened = {}, closed = 0 }

    function mgr:openLuaWebSocket(url)
        local handle = {
            url = url,
            _open = true,
            sent = {},
        }
        sockets[#sockets + 1] = handle
        self.opened[#self.opened + 1] = url

        function handle:is_open()
            return self._open
        end

        function handle:send(text, _len)
            if not self._open then return false end
            self.sent[#self.sent + 1] = text
            frames[#frames + 1] = text
            return true
        end

        function handle:close()
            self._open = false
            return true
        end

        return handle
    end

    function mgr:closeLuaWebSocket(handle)
        if handle and handle.close then
            handle:close()
        end
        self.closed = self.closed + 1
        return true
    end

    return mgr
end

local function new_cjson()
    local escapes = {
        ['"'] = '\\"',
        ["\\"] = "\\\\",
        ["\b"] = "\\b",
        ["\f"] = "\\f",
        ["\n"] = "\\n",
        ["\r"] = "\\r",
        ["\t"] = "\\t",
    }

    local function quote(s)
        return '"' .. s:gsub('[%z\1-\31\\"]', function(c)
            return escapes[c] or string.format("\\u%04x", string.byte(c))
        end) .. '"'
    end

    local function keyOrder(a, b)
        local ta, tb = type(a), type(b)
        if ta ~= tb then return ta < tb end
        if ta == "number" or ta == "string" then return a < b end
        return tostring(a) < tostring(b)
    end

    local encode

    function encode(value)
        local kind = type(value)
        if kind == "nil" then return "null" end
        if kind == "boolean" then return value and "true" or "false" end
        if kind == "number" then
            if value ~= value or value == math.huge or value == -math.huge then return "null" end
            return string.format("%.14g", value)
        end
        if kind == "string" then return quote(value) end
        if kind ~= "table" then return "null" end

        local keys, count = {}, 0
        for k in next, value do
            count = count + 1
            keys[count] = k
        end
        local is_array = count > 0
        if is_array then
            for i = 1, count do
                if keys[i] ~= i then
                    is_array = false
                    break
                end
            end
        end
        if is_array then
            local parts = {}
            for i = 1, count do parts[i] = encode(value[i]) end
            return "[" .. table.concat(parts, ",") .. "]"
        end
        table.sort(keys, keyOrder)
        local parts = {}
        for i = 1, count do
            parts[i] = quote(tostring(keys[i])) .. ":" .. encode(value[keys[i]])
        end
        return "{" .. table.concat(parts, ",") .. "}"
    end

    local decode_value

    local function skip(text, pos)
        local _, stop = text:find("^[ \t\r\n]*", pos)
        return (stop or pos - 1) + 1
    end

    local function decode_string(text, pos)
        local out, i = {}, pos + 1
        while i <= #text do
            local c = text:sub(i, i)
            if c == '"' then return table.concat(out), i + 1 end
            if c == "\\" then
                local n = text:sub(i + 1, i + 1)
                if n == "u" then
                    local code = tonumber(text:sub(i + 2, i + 5), 16) or 0
                    out[#out + 1] = string.char(code % 256)
                    i = i + 6
                else
                    local mapped = {
                        b = "\b", f = "\f", n = "\n", r = "\r", t = "\t",
                        ['"'] = '"', ["\\"] = "\\", ["/"] = "/",
                    }
                    out[#out + 1] = mapped[n] or n
                    i = i + 2
                end
            else
                out[#out + 1] = c
                i = i + 1
            end
        end
        error("unterminated string", 0)
    end

    decode_value = function(text, pos)
        pos = skip(text, pos)
        local c = text:sub(pos, pos)
        if c == "{" then
            local out = {}
            pos = skip(text, pos + 1)
            if text:sub(pos, pos) == "}" then return out, pos + 1 end
            while true do
                local key
                key, pos = decode_string(text, skip(text, pos))
                pos = skip(text, pos)
                if text:sub(pos, pos) ~= ":" then error("expected ':'", 0) end
                local value
                value, pos = decode_value(text, pos + 1)
                out[key] = value
                pos = skip(text, pos)
                local sep = text:sub(pos, pos)
                if sep == "}" then return out, pos + 1 end
                if sep ~= "," then error("expected ',' or '}'", 0) end
                pos = pos + 1
            end
        end
        if c == "[" then
            local out = {}
            pos = skip(text, pos + 1)
            if text:sub(pos, pos) == "]" then return out, pos + 1 end
            local index = 0
            while true do
                local value
                value, pos = decode_value(text, pos)
                index = index + 1
                out[index] = value
                pos = skip(text, pos)
                local sep = text:sub(pos, pos)
                if sep == "]" then return out, pos + 1 end
                if sep ~= "," then error("expected ',' or ']'", 0) end
                pos = pos + 1
            end
        end
        if c == '"' then return decode_string(text, pos) end
        if text:sub(pos, pos + 3) == "true" then return true, pos + 4 end
        if text:sub(pos, pos + 4) == "false" then return false, pos + 5 end
        if text:sub(pos, pos + 3) == "null" then return nil, pos + 4 end
        local number = text:match("^-?%d+%.?%d*[eE]?[-+]?%d*", pos)
        if number and number ~= "" then return tonumber(number), pos + #number end
        error("unexpected character at " .. pos, 0)
    end

    local cjson = {}

    cjson.encode = encode

    function cjson.decode(text)
        if type(text) ~= "string" then error("expected a string", 2) end
        local value, pos = decode_value(text, 1)
        pos = skip(text, pos)
        if pos <= #text then error("trailing data at " .. pos, 2) end
        return value
    end

    return cjson
end

local GLOBALS = {
    "threadpool",
    "LuaWebSocketMgr",
    "AccountManager",
    "ChatContentFrameEvent",
}

-- Globals the bundle publishes. install() clears them so every install starts
-- from a clean client; otherwise a second install's bundle would reuse the
-- first one's socket (whose transport points at a dead install) and every frame
-- would land in the wrong game's frame list.
local PUBLISHED = {
    "MWRCClient",
    "MWRCWebSocket",
    "MWRC",
    "MWRCLoaded",
}

function F.install(opts)
    opts = opts or {}
    local prints, frames, sockets = {}, {}, {}
    local threadpool = new_threadpool(prints)
    local websocket = new_websocket(frames, sockets)
    local account = {
        uin = opts.uin or 1,
        nick = opts.nick or "host",
        getUin = function(self) return self.uin end,
        getNickName = function(self) return self.nick end,
    }
    local chats = { count = 0 }
    local chat_event = function(...)
        chats.count = chats.count + 1
        chats[chats.count] = { ... }
    end
    chats.original = chat_event
    local cjson = new_cjson()

    local saved = {}
    for i = 1, #GLOBALS do
        local name = GLOBALS[i]
        saved[name] = rawget(_G, name)
    end
    local saved_published = {}
    for i = 1, #PUBLISHED do
        local name = PUBLISHED[i]
        saved_published[name] = rawget(_G, name)
    end
    local saved_preload = package.preload["cjson"]
    local saved_require = rawget(_G, "require")

    _G.threadpool = threadpool
    _G.LuaWebSocketMgr = websocket
    _G.AccountManager = account
    _G.ChatContentFrameEvent = chat_event
    for i = 1, #PUBLISHED do
        rawset(_G, PUBLISHED[i], nil)
    end
    package.preload["cjson"] = function() return cjson end
    if type(saved_require) ~= "function" then
        _G.require = function(name)
            local preload = package.preload[name]
            if preload then return preload() end
            error("module '" .. tostring(name) .. "' not found", 2)
        end
    end

    local handle = {
        threadpool = threadpool,
        env = threadpool.env,
        websocket = websocket,
        account = account,
        chats = chats,
        cjson = cjson,
        prints = prints,
        frames = frames,
        sockets = sockets,
    }

    function handle.publish(text)
        local socket = sockets[#sockets]
        if not socket then return false end
        if not socket._open then return false end
        return text
    end

    function handle.printsOf(tag)
        local out = {}
        for i = 1, #prints do
            if prints[i].tag == tag then out[#out + 1] = prints[i] end
        end
        return out
    end

    function handle.uninstall()
        for i = 1, #GLOBALS do
            local name = GLOBALS[i]
            rawset(_G, name, saved[name])
        end
        for i = 1, #PUBLISHED do
            local name = PUBLISHED[i]
            rawset(_G, name, saved_published[name])
        end
        package.preload["cjson"] = saved_preload
        if type(saved_require) ~= "function" then
            _G.require = saved_require
        end
    end

    function handle.frameCount()
        return #frames
    end

    return handle
end

return F
