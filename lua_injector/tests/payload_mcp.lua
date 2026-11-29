local log = threadpool.env.sendprint
local say = function(t) pcall(log, t) end

local function readfile(path)
    local file = io.open(path, "rb")
    if not file then return nil end
    local data = file:read("*a")
    file:close()
    return data
end

local client_src = readfile("client.lua")
local mcp_src = readfile("mcp_client.lua")
if not client_src or not mcp_src then
    say("missing inputs: client=" .. tostring(client_src ~= nil) .. " mcp=" .. tostring(mcp_src ~= nil))
    return
end

local ok, err = pcall(function()
    local chunk = assert(MWRC.loadstring(client_src, "=MWRCClient"))
    chunk()
end)
say("MWRCClient loaded: " .. tostring(ok) .. (ok and "" or (" / " .. tostring(err))))
if not ok then return end

local loader = MWRCClient.rawLoadstring
say("MWRCClient.rawLoadstring: " .. tostring(type(loader)) .. " differs from global=" .. tostring(loader ~= _G.loadstring))
if type(loader) ~= "function" then return end

local compiled, compile_err = loader(mcp_src, "=miniworld-mcp")
if not compiled then
    say("MCP compile failed: " .. tostring(compile_err))
    return
end

UGCGetInst = UGCGetInst or function() return nil end
GetInst = GetInst or function() return nil end

local ran, plugin = pcall(compiled)
if not ran or type(plugin) ~= "table" then
    say("MCP load failed: " .. tostring(plugin))
    return
end

local count = 0
for _ in pairs(plugin.tools or {}) do count = count + 1 end
say("MCP tools registered: " .. tostring(count))

local result = plugin.tools.exec_code({ code = "return 6 * 7", name = "=probe" })
say("exec_code -> " .. tostring(result.success) .. " / " .. tostring(result.result))
