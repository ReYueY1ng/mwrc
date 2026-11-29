-- tests/lua/run.lua
--
-- Dependency-free test runner for the MWRC client modules.
--
--   luajit tests/lua/run.lua            run every suite
--   luajit tests/lua/run.lua --list     print one test name per line
--   luajit tests/lua/run.lua <filter>   run suites/cases whose name contains <filter>
--
-- Every tests/lua/test_*.lua is discovered automatically. A suite declares its
-- cases as `local function test_<name>()` and returns them in declaration order
-- (``return { test_a, test_b }``); the runner reads the names from the source so
-- a `--list` line always corresponds to a `local function test_` line. A case
-- fails when it raises; the runner prints one PASS <name> line per passing
-- case, names each failure with its error, and exits non-zero on any failure.

local script = (arg and arg[0]) or "tests/lua/run.lua"
local TESTS_DIR = script:match("^(.*)[/\\][^/\\]+$") or "."
if TESTS_DIR == "" then TESTS_DIR = "." end

local function exists(path)
    local f = io.open(path, "rb")
    if f then
        f:close()
        return true
    end
    return false
end

local ROOT = TESTS_DIR:gsub("[/\\]tests[/\\]lua$", "")
if not exists(ROOT .. "/client/lua/serialize.lua") then
    local parent = TESTS_DIR .. "/../.."
    if exists(parent .. "/client/lua/serialize.lua") then
        ROOT = parent
    else
        ROOT = "."
    end
end
if ROOT == "" then ROOT = "." end

_G.MWRC_TEST_ROOT = ROOT
_G.MWRC_TEST_DIR = TESTS_DIR

local function shell_lines(cmd)
    local pipe = io.popen(cmd)
    if not pipe then return {} end
    local out = {}
    for line in pipe:lines() do
        if line ~= "" then out[#out + 1] = line end
    end
    pipe:close()
    table.sort(out)
    return out
end

local function discover()
    local dir = TESTS_DIR:gsub("'", "'\\''")
    local names = shell_lines("ls -1 '" .. dir .. "' 2>/dev/null")
    local suites = {}
    for i = 1, #names do
        local name = names[i]
        if name:match("^test_.*%.lua$") then
            suites[#suites + 1] = name
        end
    end
    return suites
end

local function declared_names(path)
    local f = io.open(path, "rb")
    if not f then return {} end
    local names = {}
    for line in f:lines() do
        local name = line:match("^local function (test_[%w_]+)")
        if name then names[#names + 1] = name end
    end
    f:close()
    return names
end

local function load_suite(file)
    local path = TESTS_DIR .. "/" .. file
    local chunk, err = loadfile(path)
    if not chunk then
        return nil, err
    end
    local ok, result = pcall(chunk)
    if not ok then
        return nil, result
    end
    if type(result) ~= "table" then
        return nil, path .. " did not return a list of cases"
    end

    local names = declared_names(path)
    local cases, declared = {}, 0
    for i = 1, #result do
        local entry = result[i]
        if type(entry) == "function" then
            declared = declared + 1
            local name = names[declared]
            if not name then
                return nil, string.format(
                    "%s returns %d functions but declares only %d `local function test_` cases",
                    path, #result, #names)
            end
            cases[#cases + 1] = { name = name, run = entry }
        elseif type(entry) == "table" and type(entry.name) == "string" and type(entry.run) == "function" then
            cases[#cases + 1] = { name = entry.name, run = entry.run }
        else
            return nil, string.format("%s case #%d is neither a function nor { name, run }", path, i)
        end
    end
    if declared ~= #names then
        return nil, string.format(
            "%s declares %d `local function test_` cases but returns %d of them",
            path, #names, declared)
    end
    return cases, nil
end

local function filter_of()
    for i = 1, #arg do
        local a = arg[i]
        if a == "--list" then
            return nil, true
        elseif a:sub(1, 2) ~= "--" then
            return a, false
        end
    end
    return nil, false
end

local wanted, listing = filter_of()
local suites = discover()
assert(#suites > 0, "no tests/lua/test_*.lua found under " .. TESTS_DIR)

local collected = {}
for i = 1, #suites do
    local file = suites[i]
    local cases, err = load_suite(file)
    if not cases then
        io.stderr:write("LOAD FAIL " .. file .. ": " .. tostring(err) .. "\n")
        os.exit(1)
    end
    local selected = {}
    for j = 1, #cases do
        local case = cases[j]
        if not wanted or case.name:find(wanted, 1, true) or file:find(wanted, 1, true) then
            selected[#selected + 1] = case
        end
    end
    if #selected > 0 then
        collected[#collected + 1] = { file = file, cases = selected }
    end
end
assert(#collected > 0, "no test matched filter " .. tostring(wanted))

local total = 0
for i = 1, #collected do total = total + #collected[i].cases end

if listing then
    for i = 1, #collected do
        for j = 1, #collected[i].cases do
            io.write(collected[i].cases[j].name, "\n")
        end
    end
    os.exit(0)
end

local passed, failed = 0, 0
local failures = {}
for i = 1, #collected do
    local suite = collected[i]
    for j = 1, #suite.cases do
        local case = suite.cases[j]
        local ok, err = pcall(case.run)
        if ok then
            passed = passed + 1
            io.write("PASS ", case.name, "\n")
        else
            failed = failed + 1
            io.write("FAIL ", case.name, "\n")
            failures[#failures + 1] = { name = case.name, file = suite.file, err = err }
        end
    end
end

io.write(string.format("\n%d passed, %d failed, %d total\n", passed, failed, total))
for i = 1, #failures do
    io.write(string.format("FAILED %s (%s): %s\n", failures[i].name, failures[i].file, tostring(failures[i].err)))
end

if passed ~= total then
    os.exit(1)
end
os.exit(0)
