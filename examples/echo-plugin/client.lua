-- examples/echo-plugin/client.lua
--
-- EchoPlugin, client half. The MWRC client loads this file as source text and
-- calls the lifecycle table it returns: OnLoad, OnEnable, OnDisable, OnUnload.
--
-- It listens for the EchoRequest the server half sends and answers with one
-- EchoReply carrying the original text plus MWRCClient.dump of a small table.
--
-- Everything it uses is published by client/Main.lua on _G.MWRCClient:
--   MWRCClient.eventMgr:addEvent(name, fn) / removeEvent(name, handle)
--   MWRCClient.sendRemoteEvent(name, data)
--   MWRCClient.dump(value, opts)
--
-- Requires Lua 5.1: no goto, no table.unpack.

local RequestType = "EchoRequest"
local ReplyType = "EchoReply"

local echo = {}

local client = nil
local handle = nil

local function on_request(message)
    -- A downlink arrives as a whole envelope: {"protocol":1,"type":...,"data":{...}}.
    -- Main.lua hands the envelope table straight to the handler.
    local payload = message.data or message
    local text = tostring(payload.message or "")
    local player = tostring(payload.playername or "?")

    local summary = {
        playername = player,
        length = #text,
        bytes = { first = string.sub(text, 1, 32), total = #text },
    }
    -- sendRemoteEvent copies `data` under the key "data" and stamps "type", so
    -- the frame it emits is an envelope: {"type":"EchoReply","data":{...}}.
    -- That shape is what docs/PROTOCOL.md accepts for any plugin-private type,
    -- so the payload goes in as-is instead of being nested a second time.
    client:sendRemoteEvent(ReplyType, {
        echo = text,
        dump = client.dump(summary, { mode = "indent" }),
    })
    return true
end

function echo:OnLoad()
    client = _G.MWRCClient
end

function echo:OnEnable()
    client = client or _G.MWRCClient
    if type(client) ~= "table" or type(client.eventMgr) ~= "table" then
        error("MWRCClient is not published; load the MWRC client bundle first")
    end
    if handle == nil then
        handle = client.eventMgr:addEvent(RequestType, on_request)
    end
    return true
end

function echo:OnDisable()
    if client ~= nil and handle ~= nil and type(client.eventMgr) == "table" then
        client.eventMgr:removeEvent(RequestType, handle)
    end
    handle = nil
    return true
end

function echo:OnUnload()
    return echo:OnDisable()
end

return echo
