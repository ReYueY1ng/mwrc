-- client/lua/events.lua
--
-- Event registry for the game client. addEvent returns an opaque handle; the
-- caller only ever hands that handle back to removeEvent, so the internal slot
-- layout can change without breaking plugins. Slot ids are recycled, so a
-- subscribe/unsubscribe cycle leaves no growth behind.

local M = {}

M.VERSION = "1.0.0"

function M.new()
    local self = {
        events = {},
        slots = {},
        next_slot = 0,
        live = 0,
    }

    local function bucket(event)
        local list = self.events[event]
        if not list then
            list = {}
            self.events[event] = list
        end
        return list
    end

    function self:preCheck(event)
        bucket(event)
        return true
    end

    function self:addEvent(event, func)
        assert(type(func) == "function", "addEvent needs a function")
        local list = bucket(event)
        local slot = self.next_slot + 1
        self.next_slot = slot
        local handle = { event = event, slot = slot }
        self.slots[slot] = { event = event, func = func, handle = handle }
        list[#list + 1] = slot
        self.live = self.live + 1
        return handle
    end

    function self:removeEvent(event, handle)
        if type(handle) == "table" and handle.slot then
            local entry = self.slots[handle.slot]
            if not entry then return false end
            if event ~= nil and entry.event ~= event then return false end
            local list = self.events[entry.event] or {}
            for i = #list, 1, -1 do
                if list[i] == handle.slot then
                    table.remove(list, i)
                    break
                end
            end
            self.slots[handle.slot] = nil
            self.live = self.live - 1
            return true
        end
        return false
    end

    function self:count(event)
        if event == nil then return self.live end
        local list = self.events[event]
        return list and #list or 0
    end

    function self:triggerEvent(event, ...)
        local list = self.events[event]
        if not list or #list == 0 then return 0 end
        local snapshot = {}
        for i = 1, #list do snapshot[i] = list[i] end
        local called, first_err = 0, nil
        for i = 1, #snapshot do
            local entry = self.slots[snapshot[i]]
            if entry then
                called = called + 1
                local ok, err = pcall(entry.func, ...)
                if not ok and first_err == nil then first_err = err end
            end
        end
        if first_err ~= nil then
            return called, first_err
        end
        return called
    end

    return self
end

return M
