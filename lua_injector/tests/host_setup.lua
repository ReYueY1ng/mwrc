local IDLING, PROCESSING = 0, 1

local env = {
    c = 0,
    msec = 0,
    sec = 0,
    seed = 1,
    free_thread_stack_len = 0,
    free_thread_stack = {},
    working_thread = {},
    frame_callback = {},
    threadid2thread = {},
    threadid_idx = 1,
    timer_list = {},
    eid2tid = {},
}
env.sendprint = function(input) print("[sendprint] " .. tostring(input)) end

local threadpool = { env = env, status = { IDLING = IDLING, PROCESSING = PROCESSING } }
_G.threadpool = threadpool

local function new_thread(id)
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
            if not ok then print("thread error: " .. tostring(err)) end
            return true
        end,
    }
    coroutine.resume(co)
    env.threadid2thread[id] = thread
    env.free_thread_stack_len = env.free_thread_stack_len + 1
    env.free_thread_stack[env.free_thread_stack_len] = thread
    return thread
end

function threadpool:add_thread(num)
    for _ = 1, num do
        new_thread(env.threadid_idx)
        env.threadid_idx = env.threadid_idx + 1
    end
end

function threadpool:work(func, ...)
    if type(func) ~= "function" then return false, "not a func" end
    if env.free_thread_stack_len == 0 then self:add_thread(10) end
    local thread = env.free_thread_stack[env.free_thread_stack_len]
    if not thread then return false, "no free thread .." end
    if thread.status ~= IDLING then return false, "no free thread .." end
    env.free_thread_stack_len = env.free_thread_stack_len - 1
    thread.status = PROCESSING
    env.working_thread[#env.working_thread + 1] = thread
    local ok, err = pcall(func, ...)
    thread.status = IDLING
    env.free_thread_stack_len = env.free_thread_stack_len + 1
    env.free_thread_stack[env.free_thread_stack_len] = thread
    if not ok then print("work error: " .. tostring(err)) end
    return true
end

function threadpool:tick(func, ...)
    env.seed = env.seed + 1
    local seq = env.seed
    table.insert(env.frame_callback, { seq, func, ... })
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
    env.msec = env.msec + 50
    env.sec = math.floor(env.msec / 1000)
    for _, cb in ipairs(env.frame_callback) do
        cb[2](env.c)
    end
end

table.getinfo = table.getinfo or function(...) return debug.getinfo(...) end
table.getfenv = table.getfenv or function(f) return getfenv(f) end
table.getmetatable = table.getmetatable or getmetatable

LuaWebSocketMgr = LuaWebSocketMgr or {}
LuaWebSocketMgr.openLuaWebSocket = LuaWebSocketMgr.openLuaWebSocket or function() return nil end
LuaWebSocketMgr.closeLuaWebSocket = LuaWebSocketMgr.closeLuaWebSocket or function() end
ChatContentFrameEvent = ChatContentFrameEvent or function() end
AccountManager = AccountManager or { getUin = function() return 1 end, getNickName = function() return "host" end }

package.preload["cjson"] = function()
    local cjson = {}
    local function encode(value)
        local t = type(value)
        if t == "nil" then return "null" end
        if t == "number" or t == "boolean" then return tostring(value) end
        if t == "string" then return '"' .. value:gsub('"', '\\"') .. '"' end
        if t == "table" then
            local is_array = #value > 0
            local out = {}
            if is_array then
                for i = 1, #value do out[#out + 1] = encode(value[i]) end
                return "[" .. table.concat(out, ",") .. "]"
            end
            for k, v in pairs(value) do
                out[#out + 1] = '"' .. tostring(k) .. '":' .. encode(v)
            end
            return "{" .. table.concat(out, ",") .. "}"
        end
        return "null"
    end
    cjson.encode = encode
    cjson.decode = function() return {} end
    return cjson
end
