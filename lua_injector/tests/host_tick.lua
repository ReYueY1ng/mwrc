local total = (total or 0) + 1
if threadpool and threadpool.update then threadpool:update() end
print("[host] frame " .. total .. " marker=" .. tostring(mwrc_selftest_marker))
return total
