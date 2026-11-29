-- Runs inside the game VM through the loader, so it may only rely on what the
-- boot chunk publishes (MWRC_CONFIG, MWRC.loadstring). The result file is what
-- run.sh asserts on: sendprint output is not enough to tell a report from a crash.
local say = function(text) pcall(threadpool.env.sendprint, text) end

local results = {}
local function check(name, value)
    results[#results + 1] = name .. '=' .. tostring(value)
    say('config: ' .. name .. '=' .. tostring(value))
end

local function write_results(path)
    local file = io and io.open and io.open(path, 'wb')
    if not file then
        say('config: cannot write ' .. path)
        return false
    end
    file:write(table.concat(results, '\n'), '\n', 'payload_config ok\n')
    file:close()
    return true
end

local function raw_loader()
    local box = rawget(_G, 'MWRC')
    if type(box) == 'table' and type(box.loadstring) == 'function' then
        return box.loadstring, 'MWRC.loadstring'
    end
    return nil, 'missing'
end

local function compile(code)
    local loader, where = raw_loader()
    if type(loader) ~= 'function' then
        return nil, 'no raw loader (' .. tostring(where) .. ')'
    end
    return loader(code, '=payload_config')
end

local cfg = rawget(_G, 'MWRC_CONFIG')
check('config_type', type(cfg))
if type(cfg) == 'table' then
    check('host', cfg.host)
    check('port', cfg.port)
    check('protocol', cfg.protocol)
    check('token_len', #tostring(cfg.token))
end

local loader, where = raw_loader()
check('loader', where)
if loader then
    local chunk, err = loader('return 40 + 2', '=payload_config')
    local ok, value = false, err
    if chunk then ok, value = pcall(chunk) end
    check('compiled', tostring(ok) .. '/' .. tostring(value))
end

-- Without a compiler the payload must return nil, err and keep running: a
-- missing MWRC.loadstring is a reported condition, never a crash.
local box = rawget(_G, 'MWRC')
local saved = type(box) == 'table' and box.loadstring or nil
if type(box) == 'table' then rawset(box, 'loadstring', nil) end
local missing, missing_where = raw_loader()
local fn, err = compile('return 1')
check('missing_loader', missing == nil and missing_where or 'unexpected')
check('missing_compile', fn == nil and 'reported: ' .. tostring(err) or 'compiled anyway')
say('config: MWRC.loadstring missing -> reported, not crashed')
if saved ~= nil then rawset(box, 'loadstring', saved) end
check('restored', type(rawget(_G, 'MWRC').loadstring) == 'function')

write_results('payload_cfg.out')
say('config: payload_config ok')
