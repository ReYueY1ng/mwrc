local say = function(t) pcall(threadpool.env.sendprint, t) end

local policy, policy_err = loadstring("return 1 + 1", "=policy")
say("global loadstring -> " .. tostring(policy) .. " / " .. tostring(policy_err))

local f, err = MWRC.loadstring("return 40 + 2", "=dynamic")
if type(f) ~= "function" then
    say("MWRC.loadstring failed: " .. tostring(err))
    return
end
local ok, value = pcall(f)
say("MWRC.loadstring -> " .. tostring(ok) .. " / " .. tostring(value))

local bad, baderr = MWRC.loadstring("return (", "=broken")
say("syntax error path -> " .. tostring(bad) .. " / " .. tostring(baderr))
