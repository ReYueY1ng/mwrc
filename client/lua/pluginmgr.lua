-- client/lua/pluginmgr.lua
--
-- Client plugin lifecycle. The Lua-visible contract is unchanged from the
-- legacy DumpTable client: a plugin is a table returned by its chunk with
-- optional OnLoad / OnEnable / OnDisable / OnUnload methods, invoked as
-- plugin:OnLoad() and so on.
--
-- Everything the module touches outside itself is injected:
--   opts.load(source, name) -> chunk | nil, err    (native loader)
--   opts.notify(tag, message, level)                (print back to the server)

local M = {}

M.VERSION = "1.0.0"

function M.new(opts)
    opts = opts or {}
    local notify = opts.notify or function() end
    local loader = opts.load

    local self = {
        loadedPlugins = {},
        plugins = {},
    }

    local function say(message, level)
        pcall(notify, "ClientPluginMgr", message, level)
    end

    function self:loadPlugin(scriptstr, name, plugin_path)
        if type(name) ~= "string" or name == "" then
            say("loadPlugin needs a plugin name", "error")
            return false
        end
        if self.loadedPlugins[name] then
            say(name .. " was already loaded.")
            return true
        end
        if type(loader) ~= "function" then
            say("Failed to load " .. name .. ": no loader available", "error")
            return false
        end

        say("Loading " .. name)
        local chunk, err = loader(scriptstr, name)
        if type(chunk) ~= "function" then
            say("Failed to load " .. name .. ": " .. tostring(err), "error")
            return false
        end

        local ok, plugin = pcall(chunk)
        if not ok then
            say("Failed to load " .. name .. ": " .. tostring(plugin), "error")
            return false
        end
        if type(plugin) ~= "table" then
            say("Returned type of " .. name .. " is not table!", "warning")
            self.loadedPlugins[name] = plugin
            self.plugins[name] = true
            return true
        end

        plugin.plugin_path = plugin_path or nil
        self.loadedPlugins[name] = plugin
        self.plugins[name] = false

        if type(plugin.OnLoad) == "function" then
            local loaded, load_err = pcall(plugin.OnLoad, plugin)
            if not loaded then
                say("Failed to load " .. name .. ": " .. tostring(load_err), "error")
                self.loadedPlugins[name] = nil
                self.plugins[name] = nil
                return false
            end
        end
        return self:enablePlugin(name)
    end

    function self:unloadPlugin(name)
        if not self.loadedPlugins[name] then
            say(name .. " was not loaded.")
            return false
        end
        self:disablePlugin(name)
        say("Unloading " .. name)
        local plugin = self.loadedPlugins[name]
        if type(plugin) == "table" and type(plugin.OnUnload) == "function" then
            local ok, err = pcall(plugin.OnUnload, plugin)
            if not ok then
                say("Error while unloading " .. name .. ": " .. tostring(err), "error")
            end
        end
        self.loadedPlugins[name] = nil
        self.plugins[name] = nil
        return true
    end

    function self:enablePlugin(name)
        local plugin = self.loadedPlugins[name]
        if plugin == nil then
            say(name .. " was not loaded.")
            return false
        end
        if self.plugins[name] then
            say(name .. " was already enabled.")
            return true
        end
        say("Enabling " .. name)
        if type(plugin) ~= "table" or type(plugin.OnEnable) ~= "function" then
            self.plugins[name] = true
            return true
        end
        local ok, err = pcall(plugin.OnEnable, plugin)
        if not ok then
            say("Failed to enable " .. name .. ": " .. tostring(err), "error")
            if type(plugin.OnDisable) == "function" then
                pcall(plugin.OnDisable, plugin)
            end
            self.loadedPlugins[name] = nil
            self.plugins[name] = nil
            return false
        end
        self.plugins[name] = true
        return true
    end

    function self:disablePlugin(name)
        if not self.plugins[name] then
            say(name .. " was not enabled.")
            return false
        end
        say("Disabling " .. name)
        local plugin = self.loadedPlugins[name]
        self.plugins[name] = false
        if type(plugin) ~= "table" or type(plugin.OnDisable) ~= "function" then
            return true
        end
        local ok, err = pcall(plugin.OnDisable, plugin)
        if not ok then
            say("Error while disabling " .. name .. ": " .. tostring(err), "error")
        end
        return true
    end

    function self:getPlugin(name)
        return self.loadedPlugins[name]
    end

    function self:list()
        local names = {}
        for name in pairs(self.plugins) do names[#names + 1] = name end
        table.sort(names)
        return names
    end

    return self
end

return M
