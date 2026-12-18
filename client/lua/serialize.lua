-- client/lua/serialize.lua
--
-- Deterministic Lua serializer for the MWRC game client.
--
-- Derived from miniworld-scripts/3.0/environments/dump_env.lua (MIT License,
-- same copyright holder) - see NOTICE. Changes from the original: metatables are
-- dumped for userdata and tables (debug.getmetatable sees through a protected
-- metatable), tolua values (userdata and tables) carry their tolua.type() name,
-- no service annotation in the output, an explicit item/byte cap on top of the
-- depth cap, a stable ordering for non-string/number keys, and tolua's
-- "tolua_ubox" is reduced to its entry count instead of walked.
--
-- Contract:
--   M.dump(value, opts) -> string
--     opts = { max_depth = 8, max_items = 200, max_bytes = 65536,
--              mode = "lua" | "indent", sort = true, meta = true }
--   M.dump_to_file(value, path, opts) -> path, nil  |  nil, err
--
-- Output shape (loadable by loadstring; keys sorted strings -> numbers -> other):
--   <table>          nested literal, one entry per line, 4-space indent
--   {"$ref" = {...}} a table already emitted elsewhere, by key-segment path
--   {"$userdata" = "<s>"} a userdata/thread; 0x addresses become #1, #2, ...
--   {"$userdata" = "<s>", ["$meta"] = <table>} a userdata's metatable (meta=true)
--   ["$meta"] = <table> a table's metatable (meta=true); shared metatables use $ref
--   ["$tolua"] = "<type>" the tolua.type() name of a userdata or table, when tolua is loaded
--   {"$tolua" = { entries = <n> }} summary of a tolua "tolua_ubox" table
--   {"$truncated" = true} the depth cap was hit
--   $$name           a real key that starts with "$" (one extra "$" escapes it)
--
-- The chunk never emits "@service", "@mtype", "@rtype", "@builtin",
-- "@<source>:<line>" or a "---@meta" header, and never inspects a function's
-- upvalues: the only introspection it does is the parameter list.

local M = {}

M.VERSION = "1.4.0"

M.DEFAULTS = {
    max_depth = 8,
    max_items = 200,
    max_bytes = 65536,
    mode = "lua",
    sort = true,
    meta = true,
}

-- dump_to_file raises the byte cap: the console-sized 64 KB is a preview cap.
M.FILE_MAX_BYTES = 8 * 1024 * 1024

-- Structural keys this writer may emit. A real key starting with "$" is escaped
-- by doubling it, so it reads back intact.
M.RESERVED = {
    ["$meta"] = true,
    ["$ref"] = true,
    ["$userdata"] = true,
    ["$truncated"] = true,
    ["$tolua"] = true,
}

local genv = _G
local type, tostring, select, pcall, next, getmetatable =
    type, tostring, select, pcall, next, getmetatable
local floor, abs, huge = math.floor, math.abs, math.huge
local sformat, sbyte, sgsub = string.format, string.byte, string.gsub
local tsort, tconcat = table.sort, table.concat
local debuglib = genv and genv.debug

local INDENT = "    "
local SHAPE_BUDGET = 6
local IDENT = "^[%a_][%w_]*$"

local function num2str(n)
    if n ~= n then return "0/0" end
    if n == huge then return "1/0" end
    if n == -huge then return "-1/0" end
    if n == floor(n) and abs(n) < 1e15 then return sformat("%d", n) end
    return sformat("%.14g", n)
end

local function quote(s)
    local out = sgsub(s, '[%z\1-\31\\"]', function(c)
        if c == "\\" then return "\\\\" end
        if c == '"' then return '\\"' end
        if c == "\n" then return "\\n" end
        if c == "\r" then return "\\r" end
        if c == "\t" then return "\\t" end
        return sformat("\\%03d", sbyte(c))
    end)
    return '"' .. out .. '"'
end

local function safeStr(v)
    local ok, s = pcall(tostring, v)
    if ok and s ~= nil then return s end
    return "<" .. type(v) .. ">"
end

local TOLUA_UBOX = "tolua_ubox"

-- debug.getmetatable sees through a protected "__metatable"; tolua class tables
-- and table bindings such as gmvc are the cases that matter here. Returns a table
-- or nil and never raises.
local function getMeta(v)
    if debuglib and debuglib.getmetatable then
        local ok, mt = pcall(debuglib.getmetatable, v)
        if ok and type(mt) == "table" then return mt end
    end
    if getmetatable then
        local ok, mt = pcall(getmetatable, v)
        if ok and type(mt) == "table" then return mt end
    end
    return nil
end

-- tolua.type(v) is the binding layer's own name for a tolua value (userdata or
-- table); it is absent in the UGC sandbox and returns a plain Lua type name for
-- non-tolua values.
local function toluaTypeOf(v)
    local lib = genv and genv.tolua
    if type(lib) ~= "table" then return nil end
    local ok, fn = pcall(function() return lib.type end)
    if not ok or type(fn) ~= "function" then return nil end
    local called, name = pcall(fn, v)
    if not called or type(name) ~= "string" then return nil end
    if name == "" or name == "userdata" or name == "table" or name:match("^%s*$") then return nil end
    return name
end

-- tolua keeps every live userdata in the class table's "tolua_ubox", keyed by
-- the userdata itself. Walking it only adds addresses and cycles, so the writer
-- emits its size. next() is the raw walk, so no __pairs can raise.
local function uboxCount(t)
    local n, k = 0, next(t)
    while k ~= nil do
        n = n + 1
        k = next(t, k)
    end
    return n
end

-- Raw iteration: a hostile __pairs/__index in the value must not be able to
-- change what gets dumped (and must not raise).
local function rawKeys(t)
    local keys, n = {}, 0
    local k = next(t)
    while k ~= nil do
        n = n + 1
        keys[n] = k
        k = next(t, k)
    end
    return keys
end

local function isIdentifier(s)
    return type(s) == "string" and s:match(IDENT) ~= nil
end

-- "a, b, ..." for a function value, from debug.getinfo when LuaJIT reports it.
local function paramList(fn)
    local info
    if debuglib and debuglib.getinfo then
        local ok, got = pcall(debuglib.getinfo, fn, "u")
        if ok then info = got end
    end
    if not info or info.nparams == nil then
        return "..."
    end
    local parts = {}
    for i = 1, info.nparams do
        local name
        if debuglib and debuglib.getlocal then
            local ok, got = pcall(debuglib.getlocal, fn, i)
            if ok then name = got end
        end
        if not isIdentifier(name) then name = "arg" .. i end
        parts[#parts + 1] = name
    end
    if info.isvararg then
        parts[#parts + 1] = "..."
    end
    return tconcat(parts, ", ")
end

-- Canonical text for a value, used only to order "other" keys deterministically
-- (dump_env.lua leaves them in pairs() order, which is not reproducible). It
-- never touches the writer state, so it cannot perturb $ref numbering, and it
-- never reaches the output: function keys are tie-broken by their definition
-- site, not by a memory address.
local function shapeOf(v, budget, seen)
    local t = type(v)
    if t == "nil" then return "nil" end
    if t == "boolean" then return v and "true" or "false" end
    if t == "number" then return num2str(v) end
    if t == "string" then return quote(v) end
    if t == "function" then
        local info
        if debuglib and debuglib.getinfo then
            local ok, got = pcall(debuglib.getinfo, v, "S")
            if ok then info = got end
        end
        local line = (info and info.linedefined) or 0
        return "function(" .. paramList(v) .. ")" .. tostring(line)
    end
    if t == "table" then
        if budget <= 0 then return "table" end
        if seen[v] then return "cycle" end
        seen[v] = true
        local parts, n = {}, 0
        local k = next(v)
        while k ~= nil do
            n = n + 1
            parts[n] = shapeOf(k, budget - 1, seen) .. "=" .. shapeOf(v[k], budget - 1, seen)
            k = next(v, k)
        end
        seen[v] = nil
        tsort(parts)
        return "{" .. tconcat(parts, ",") .. "}"
    end
    return "<" .. t .. ">"
end

local function normalize(opts)
    local o = {}
    opts = opts or {}
    if type(opts.max_depth) == "number" then o.max_depth = opts.max_depth else o.max_depth = M.DEFAULTS.max_depth end
    if o.max_depth < 0 then o.max_depth = 0 else o.max_depth = floor(o.max_depth) end
    if type(opts.max_items) == "number" then o.max_items = opts.max_items else o.max_items = M.DEFAULTS.max_items end
    if o.max_items < 0 then o.max_items = 0 else o.max_items = floor(o.max_items) end
    if type(opts.max_bytes) == "number" then o.max_bytes = opts.max_bytes else o.max_bytes = M.DEFAULTS.max_bytes end
    if o.max_bytes < 0 then o.max_bytes = 0 else o.max_bytes = floor(o.max_bytes) end
    o.mode = (opts.mode == "indent") and "indent" or "lua"
    o.sort = opts.sort ~= false
    o.meta = opts.meta ~= false
    return o
end

-- One emission pass. Returns the literal body plus the stats it collected.
local function emit(root, opts, item_cap)
    local st = {
        seen = {},
        path = {},
        addrs = {},
        addrn = 0,
        othern = 0,
        trunc = nil, -- { kept = n, total = m } of the first truncated table
    }

    local buf, n = {}, 0
    local function w(s)
        n = n + 1
        buf[n] = s
    end

    local indents = { [0] = "" }
    local function pad(level)
        local s = indents[level]
        if s == nil then
            s = (indents[level - 1] or "") .. INDENT
            indents[level] = s
        end
        return s
    end

    local function stableStr(v)
        local s = sgsub(safeStr(v), "0x%x+", function(addr)
            local id = st.addrs[addr]
            if not id then
                st.addrn = st.addrn + 1
                id = "#" .. st.addrn
                st.addrs[addr] = id
            end
            return id
        end)
        return s
    end

    local function emitRef(path)
        w('{ ["$ref"] = {')
        for i = 1, #path do
            if i > 1 then w(", ") end
            local seg = path[i]
            if type(seg) == "number" then
                w(num2str(seg))
            else
                w(quote(tostring(seg)))
            end
        end
        w("} }")
    end

    local function keyLiteral(k)
        local kt = type(k)
        if kt == "string" then
            local name = k
            if name:sub(1, 1) == "$" then name = "$" .. name end
            return "[" .. quote(name) .. "]"
        elseif kt == "number" then
            return "[" .. num2str(k) .. "]"
        end
        return nil
    end

    local emitValue

    local function emitTable(v, depth, level)
        local keys = rawKeys(v)
        local strs, nums, others = {}, {}, {}
        for i = 1, #keys do
            local k = keys[i]
            local kt = type(k)
            if kt == "string" then
                strs[#strs + 1] = k
            elseif kt == "number" then
                nums[#nums + 1] = k
            else
                others[#others + 1] = k
            end
        end

        local order = {}
        if opts.sort then
            tsort(strs)
            tsort(nums)
            if #others > 1 then
                local decorated = {}
                for i = 1, #others do
                    decorated[i] = { key = others[i], order = shapeOf(others[i], SHAPE_BUDGET, {}) }
                end
                tsort(decorated, function(a, b) return a.order < b.order end)
                for i = 1, #decorated do others[i] = decorated[i].key end
            end
        end
        for i = 1, #strs do order[#order + 1] = strs[i] end
        for i = 1, #nums do order[#order + 1] = nums[i] end
        for i = 1, #others do order[#order + 1] = others[i] end

        local total = #order
        if level == 0 and st.root_total == nil then
            st.root_total = total
        end
        local kept = total
        if kept > item_cap then kept = item_cap end
        if kept < total and st.trunc == nil then
            st.trunc = { kept = kept, total = total }
        end

        local inner = level + 1
        local p = pad(inner)
        w("{\n")
        local tolua_name = toluaTypeOf(v)
        if tolua_name then
            w(p .. '["$tolua"] = ' .. quote(stableStr(tolua_name)) .. ",\n")
        end
        if opts.meta then
            local mt = getMeta(v)
            if mt ~= nil then
                w(p .. '["$meta"] = ')
                st.path[#st.path + 1] = "$meta"
                emitValue(mt, depth + 1, inner)
                st.path[#st.path] = nil
                w(",\n")
            end
        end
        for i = 1, kept do
            local k = order[i]
            w(p)
            local seg
            local literal = keyLiteral(k)
            if literal then
                seg = k
                w(literal)
            else
                st.othern = st.othern + 1
                seg = "#k" .. st.othern
                w("[")
                st.path[#st.path + 1] = seg
                emitValue(k, depth + 1, inner)
                st.path[#st.path] = nil
                w("]")
            end
            w(" = ")
            st.path[#st.path + 1] = seg
            local val = v[k]
            if k == TOLUA_UBOX and type(val) == "table" then
                w('{ ["$tolua"] = { entries = ' .. num2str(uboxCount(val)) .. ' } }')
            else
                emitValue(val, depth + 1, inner)
            end
            st.path[#st.path] = nil
            w(",\n")
        end
        w(pad(level) .. "}")
    end

    emitValue = function(v, depth, level)
        local t = type(v)
        if t == "nil" then
            w("nil")
        elseif t == "boolean" then
            w(v and "true" or "false")
        elseif t == "number" then
            w(num2str(v))
        elseif t == "string" then
            w(quote(v))
        elseif t == "function" then
            w("function(" .. paramList(v) .. ") end")
        elseif t == "table" then
            local previous = st.seen[v]
            if previous then
                emitRef(previous)
                return
            end
            if depth > opts.max_depth then
                w('{ ["$truncated"] = true }')
                return
            end
            local copy = {}
            for i = 1, #st.path do copy[i] = st.path[i] end
            st.seen[v] = copy
            emitTable(v, depth, level)
        elseif t == "userdata" then
            local repr = quote(stableStr(v))
            local type_name = toluaTypeOf(v)
            if type_name then type_name = stableStr(type_name) end
            local mt = opts.meta and getMeta(v) or nil
            if mt == nil and type_name == nil then
                w('{ ["$userdata"] = ' .. repr .. ' }')
            elseif mt == nil then
                w('{ ["$userdata"] = ' .. repr .. ', ["$tolua"] = ' .. quote(type_name) .. ' }')
            else
                local inner = level + 1
                w("{\n")
                w(pad(inner) .. '["$userdata"] = ' .. repr .. ",\n")
                if type_name then
                    w(pad(inner) .. '["$tolua"] = ' .. quote(type_name) .. ",\n")
                end
                w(pad(inner) .. '["$meta"] = ')
                st.path[#st.path + 1] = "$meta"
                emitValue(mt, depth + 1, inner)
                st.path[#st.path] = nil
                w(",\n")
                w(pad(level) .. "}")
            end
        else
            w('{ ["$userdata"] = ' .. quote(stableStr(v)) .. ' }')
        end
    end

    emitValue(root, 0, 0)
    return tconcat(buf), st
end

local function noteOf(st)
    if not st.trunc then return nil end
    return "-- truncated: " .. st.trunc.kept .. " of " .. st.trunc.total .. " items"
end

local function assemble(body, opts, note)
    local text
    if opts.mode == "indent" then
        text = body
    else
        text = "return " .. body
    end
    if note then
        text = text .. "\n" .. note
    end
    return text .. "\n"
end

function M.dump(value, opts)
    local o = normalize(opts)
    local cap = o.max_items
    while true do
        local body, st = emit(value, o, cap)
        local text = assemble(body, o, noteOf(st))
        if #text <= o.max_bytes then
            return text
        end
        if cap == 0 then
            -- Nothing about the value fits the byte cap; keep the chunk loadable.
            local kept = 0
            local total = st.root_total or 0
            local head = (o.mode == "indent") and "" or "return "
            return head .. "nil\n-- truncated: " .. kept .. " of " .. total .. " items\n"
        end
        cap = floor(cap / 2)
    end
end

function M.load_dump(text)
    if type(text) ~= "string" or text == "" then
        return nil, "dump text must be a non-empty string"
    end
    local loader = genv.loadstring or loadstring
    local chunk, err = loader(text, "dump")
    if type(chunk) ~= "function" then
        chunk, err = loader("return " .. text, "dump")
    end
    if type(chunk) ~= "function" then
        return nil, "dump is not loadable Lua: " .. tostring(err)
    end
    local ok, value = pcall(chunk)
    if not ok then
        return nil, "dump raised while loading: " .. tostring(value)
    end
    return M.resolve_refs(value)
end

function M.resolve_refs(root)
    -- Pass 1: copy the tree without following $ref, remembering each node's copy.
    -- Pass 2: replace every $ref with the object living at its path in the *copy*,
    -- so a cycle resolves to one shared table instead of a second shallow copy.
    local copies = {}
    local function copy(node)
        if type(node) ~= "table" or node["$ref"] ~= nil then
            return node
        end
        if copies[node] then
            return copies[node]
        end
        local clone = {}
        copies[node] = clone
        for key, value in pairs(node) do
            clone[key] = copy(value)
        end
        return clone
    end
    local cloned = copy(root)

    local function fill(node)
        if type(node) ~= "table" then
            return true
        end
        if node["$ref"] ~= nil then
            return true
        end
        for key, value in pairs(node) do
            if type(value) == "table" and value["$ref"] ~= nil then
                local path = value["$ref"]
                if type(path) ~= "table" then
                    return false, "$ref is not a path table"
                end
                local target = cloned
                for i = 1, #path do
                    if type(target) ~= "table" then
                        return false, "$ref path leaves the value at segment " .. tostring(i)
                    end
                    target = target[path[i]]
                end
                node[key] = target
            elseif type(value) == "table" then
                local ok, err = fill(value)
                if not ok then
                    return false, err
                end
            end
        end
        return true
    end
    local ok, err = fill(cloned)
    if not ok then
        return nil, err
    end
    return cloned
end

function M.dump_to_file(value, path, opts)
    if type(path) ~= "string" or path == "" then
        return nil, "path must be a non-empty string"
    end
    local iolib = genv and genv.io
    if type(iolib) ~= "table" or type(iolib.open) ~= "function" then
        return nil, "io.open is not available in this environment"
    end
    local o = normalize(opts)
    if not (opts and opts.max_bytes) then
        o.max_bytes = M.FILE_MAX_BYTES
    end
    local text = M.dump(value, o)
    local handle, open_err = iolib.open(path, "wb")
    if not handle then
        return nil, "cannot open " .. path .. ": " .. tostring(open_err)
    end
    local written, write_err = handle:write(text)
    handle:close()
    if not written then
        return nil, "cannot write " .. path .. ": " .. tostring(write_err)
    end
    return path, nil, #text
end

return M
