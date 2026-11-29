-- 1.61 policy layer on top of the faithful threadpool: _G.loadstring only
-- accepts literal data, so anything that compiles a script body through it
-- fails with the game's own message.
dofile("host_setup.lua")

local native_loadstring = loadstring
SecurityMgr = { native = { loadstring = native_loadstring } }

local function policy_loadstring(code, name)
    if type(code) ~= "string" then return nil, "bad argument" end
    if code:find("[%w_%)%]]%s*%(") or code:find("%f[%w_]return%s") then
        return nil, "data parse root replacement is not allowed at byte 57"
    end
    return native_loadstring(code, name)
end

loadstring = policy_loadstring
load = policy_loadstring
loadfile = function() return nil, "loadfile is denied by policy" end
dofile = function() return nil, "dofile is denied by policy" end
