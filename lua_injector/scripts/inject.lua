local env = type(threadpool) == "table" and threadpool.env or nil

local function say(text)
    if env and type(env.sendprint) == "function" then
        pcall(env.sendprint, text)
    end
end

say("MWRC loader: payload executed inside the game Lua state")
say("lua version: " .. tostring(_VERSION))
say("threadpool.env: " .. tostring(env ~= nil))
say("LuaWebSocketMgr: " .. tostring(type(LuaWebSocketMgr) == "table"))

if type(MWRCWebSocket) == "table" and MWRCWebSocket.status then
    say("MWRC client already connected")
end

return "ok"
