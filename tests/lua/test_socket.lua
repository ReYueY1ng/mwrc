-- tests/lua/test_socket.lua
--
-- Suite for client/lua/socket.lua: the connection state machine, its backoff
-- schedule, the token handshake and the one-shot send queue. Time is a fake
-- clock owned by this file; the module never reads a wall clock.

-- `luajit tests/lua/test_socket.lua` runs this suite by handing itself to
-- tests/lua/run.lua, so both entry points share one runner and one failure
-- format. `arg` is a global (a chunk argument would not be read), and run.lua
-- exits the process, so this runs before anything else and only when no runner
-- is already driving us (`MWRC_TEST_ROOT` is what run.lua sets).
if _G.MWRC_TEST_ROOT == nil and arg and arg[0] and arg[0]:match("test_socket%.lua$") then
    local self_path = arg[0]
    local runner = self_path:gsub("[^/\\]+$", "run.lua")
    arg = { [0] = runner, "test_socket" }
    local chunk = assert(loadfile(runner), "cannot load " .. runner)
    return chunk()
end

local ROOT = _G.MWRC_TEST_ROOT or "."

local M = assert(loadfile(ROOT .. "/client/lua/socket.lua"))()

local function eq(got, want, what)
    if got ~= want then
        error(string.format("%s: expected %s, got %s", what, tostring(want), tostring(got)), 2)
    end
end

local function truthy(value, what)
    if not value then error(what .. " is falsy", 2) end
end

local function near(got, want, tolerance, what)
    if math.abs(got - want) > tolerance then
        error(string.format("%s: expected %.6f +/- %.6f, got %.6f", what, want, tolerance, got), 2)
    end
end

local function new_clock()
    local clock = { t = 0, timers = {}, seq = 0 }
    function clock.now() return clock.t end
    function clock.schedule(delay, fn)
        clock.seq = clock.seq + 1
        clock.timers[#clock.timers + 1] = { at = clock.t + (delay or 0), seq = clock.seq, fn = fn }
        return clock.seq
    end
    function clock.cancel(token)
        for i = #clock.timers, 1, -1 do
            if clock.timers[i].seq == token then
                table.remove(clock.timers, i)
                return true
            end
        end
        return false
    end
    function clock.pending() return #clock.timers end
    function clock.advance(dt)
        local target = clock.t + dt
        while true do
            local best, index
            for i = 1, #clock.timers do
                local timer = clock.timers[i]
                if timer.at <= target and (not best or timer.at < best.at
                        or (timer.at == best.at and timer.seq < best.seq)) then
                    best, index = timer, i
                end
            end
            if not best then break end
            table.remove(clock.timers, index)
            if best.at > clock.t then clock.t = best.at end
            best.fn()
        end
        clock.t = target
    end
    return clock
end

local function harness(open, opts)
    opts = opts or {}
    local clock = new_clock()
    local h = {
        clock = clock,
        opens = 0,
        closes = 0,
        frames = {},
        states = {},
        attempts_at_open = {},
    }
    local transport = {
        open = function(url)
            h.opens = h.opens + 1
            h.attempts_at_open[#h.attempts_at_open + 1] = clock.t
            h.urls = h.urls or {}
            h.urls[#h.urls + 1] = url
            return open(h, clock)
        end,
        close = function() h.closes = h.closes + 1 end,
    }
    local options = {
        host = opts.host or "127.0.0.1",
        port = opts.port or 11455,
        token = opts.token or "secret",
        now = clock.now,
        schedule = clock.schedule,
        cancel = clock.cancel,
        random = opts.random or function() return 0.5 end,
        send_raw = function(text) h.frames[#h.frames + 1] = text return true end,
        on_state = function(state, fatal) h.states[#h.states + 1] = { state = state, fatal = fatal } end,
        transport = transport,
        max_attempts = opts.max_attempts,
        handshake_timeout = opts.handshake_timeout or 10,
    }
    h.sock = M.new(options)
    return h
end

local function accept(h)
    return { id = #h.frames }
end

local function state_names(h)
    local names = {}
    for i = 1, #h.states do names[i] = h.states[i].state end
    return table.concat(names, ",")
end

local function last_state(h)
    return h.states[#h.states]
end

local function last_frame(h)
    return h.frames[#h.frames]
end

local HELLO_OK = '{"protocol":1,"type":"hello_ok","data":{"protocol":1}}'
local function mismatch() return '{"protocol":1,"type":"error","data":{"code":"PROTOCOL_MISMATCH","message":"protocol 1 required; client sent 2"}}' end
local function bad_token() return '{"protocol":1,"type":"error","data":{"code":"BAD_TOKEN","message":"token missing or invalid"}}' end

-- Independent simulation of the retry schedule, so the assertion is a
-- comparison against the formula rather than against the module's own state.
local function expected_attempts_within(seconds, random, max_attempts)
    local count, at, attempt = 1, 0, 0
    while true do
        if max_attempts and attempt >= max_attempts then return count end
        local delay = M.backoff(attempt, random)
        at = at + delay
        if at > seconds then return count end
        count = count + 1
        attempt = attempt + 1
    end
end

local function test_socket_connect_success_resets_attempts()
    local h = harness(accept)
    h.sock:connect()
    eq(h.sock:state(), "connecting", "connecting before hello_ok")
    eq(#h.frames, 1, "hello written on connect")
    truthy(last_frame(h):find('"type":"hello"', 1, true) ~= nil, "hello frame type")
    truthy(last_frame(h):find('"token":"secret"', 1, true) ~= nil, "hello carries the token")
    truthy(last_frame(h):find('"protocol":1', 1, true) ~= nil, "hello carries protocol 1")
    eq(h.sock:is_open(), false, "not open before hello_ok")
    h.sock:feed(HELLO_OK)
    eq(h.sock:state(), "open", "open after hello_ok")
    eq(h.sock:is_open(), true, "is_open after hello_ok")
    eq(h.sock:attempts(), 0, "attempt counter reset on open")
    eq(state_names(h), "connecting,open", "state log")
    eq(h.clock.pending(), 0, "no retry queued while open")
end

local function test_socket_refused_attempts_grow_and_reset_on_open()
    local allow = false
    local h = harness(function(inner)
        if allow then return accept(inner) end
        return nil, "connection refused"
    end)
    h.sock:connect()
    eq(h.sock:is_open(), false, "first attempt refused")
    eq(h.sock:attempts(), 1, "one failure counted")
    h.clock.advance(60)
    eq(h.sock:attempts(), expected_attempts_within(60, h.sock._random), "failures after 60s")
    truthy(h.opens >= 2, "retries actually happened")
    allow = true
    local due = h.clock.timers[1] and h.clock.timers[1].at
    truthy(due ~= nil, "a retry is waiting")
    h.clock.advance(due - h.clock.t)
    eq(h.sock:state(), "connecting", "the next retry reached the server")
    eq(h.opens, h.sock:attempts() + 1, "one open call per counted failure")
    h.sock:feed(HELLO_OK)
    eq(h.sock:state(), "open", "open after a recovered hello_ok")
    eq(h.sock:attempts(), 0, "counter reset by the successful handshake")
end

local function test_socket_backoff_matches_jittered_formula()
    local delays = {}
    for attempt = 0, 9 do
        local roll = (attempt * 0.25) % 1.0001
        local observed = M.backoff(attempt, function() return roll end)
        local nominal = math.min(30, 0.5 * 2 ^ attempt)
        local low, high = nominal * 0.8, math.min(30, nominal * 1.2)
        truthy(observed >= low - 1e-9 and observed <= high + 1e-9,
            string.format("attempt %d (%.4f) outside [%.4f, %.4f]", attempt, observed, low, high))
        delays[#delays + 1] = observed
    end
    near(M.backoff(3, function() return 0.5 end),
        math.min(30, 0.5 * 2 ^ 3), 1e-9, "the midpoint draw is exactly the exponential term")
    near(M.backoff(0, function() return 0 end), 0.4, 1e-9, "floor is 0.8 of the base")
    near(M.backoff(0, function() return 1 end), 0.6, 1e-9, "ceiling is 1.2 of the base")
    eq(M.backoff(0), 0.5, "no random source means the nominal delay")
    eq(M.backoff(50, function() return 1 end), 30, "capped at 30s even with jitter")
    eq(M.backoff(-3, function() return 0.5 end), 0.5, "negative attempt clamps to zero")
    for attempt = 1, #delays - 1 do
        truthy(delays[attempt] <= delays[attempt + 1] or delays[attempt + 1] == 30,
            "the jittered sequence never shrinks")
    end
end

local function test_socket_failure_delays_match_schedule_no_busy_loop()
    local h = harness(function() return nil, "connection refused" end)
    h.sock:connect()
    h.clock.advance(60)
    eq(h.opens, expected_attempts_within(60, function() return 0.5 end),
        "connect attempts over 60 fake seconds")
    local arrivals = h.attempts_at_open
    for i = 2, #arrivals do
        local gap = arrivals[i] - arrivals[i - 1]
        local nominal = M.backoff(i - 2, function() return 0.5 end)
        near(gap, nominal, 1e-9, string.format("gap before attempt %d", i))
    end
    truthy(h.opens < 20, "no busy loop: at most a handful of attempts in a minute")
    truthy(arrivals[#arrivals] <= 60, "every attempt happened inside the window")
end

local function test_socket_protocol_mismatch_is_fatal_once()
    local h = harness(accept)
    h.sock:connect()
    eq(h.opens, 1, "one attempt so far")
    h.sock:feed(mismatch())
    eq(h.opens, 1, "exactly one attempt after the mismatch")
    eq(h.sock:is_fatal(), true, "fatal flag")
    eq(h.sock:state(), "closed", "closed on protocol mismatch")
    eq(last_state(h).fatal, true, "closed state was reported as fatal")
    eq(h.clock.pending(), 0, "no retry timer armed")
    h.clock.advance(60)
    eq(h.opens, 1, "zero further attempts over the next 60s")
    eq(h.sock:attempts(), 1, "the rejected handshake counts as the only attempt")
    local ok, err = h.sock:connect()
    eq(ok, false, "connect refuses after a fatal handshake")
    truthy(tostring(err):find("fatal", 1, true) ~= nil, "refusal names the fatal state")
    eq(h.opens, 1, "a manual connect cannot revive a fatal socket")
end

local function test_socket_bad_token_is_fatal()
    local h = harness(accept)
    h.sock:connect()
    h.sock:feed(bad_token())
    eq(h.sock:is_fatal(), true, "bad token is fatal")
    eq(h.sock:state(), "closed", "closed on bad token")
    h.clock.advance(120)
    eq(h.opens, 1, "no retry after a bad token")
end

local function test_socket_queue_flushes_at_most_once_per_slot()
    local h = harness(accept)
    h.sock:send("one")
    h.sock:send("two")
    h.sock:send("three")
    eq(#h.frames, 0, "nothing written while idle")
    eq(h.sock:pending(), 3, "three frames queued")

    h.sock:connect()
    eq(#h.frames, 1, "only the hello is written on connect")
    h.sock:feed(HELLO_OK)
    eq(#h.frames, 1, "queued frames wait for their scheduled slot")
    eq(h.clock.pending(), 1, "exactly one flush timer armed")
    h.clock.advance(0)
    eq(#h.frames, 4, "the slot flushed the whole queue once")
    eq(h.sock:pending(), 0, "queue drained")

    h.sock:send("four")
    eq(#h.frames, 4, "an open send still waits for its slot")
    h.sock:send("five")
    eq(h.clock.pending(), 1, "two sends share one slot")
    h.clock.advance(0)
    eq(#h.frames, 6, "second slot wrote exactly the two new frames")
    eq(h.clock.pending(), 0, "no timer left behind")
    eq(#h.states, 2, "state callbacks stayed at connecting,open")
end

local function test_socket_queue_capped_while_closed()
    local h = harness(function() return nil, "refused" end)
    for i = 1, 150 do h.sock:send("frame-" .. i) end
    eq(h.sock:pending(), M.MAX_QUEUE, "queue capped at MAX_QUEUE")
    eq(h.sock:pending(), 100, "cap is 100 frames")
    eq(#h.frames, 0, "nothing written while refused")
end

local function test_socket_max_attempts_stops_retrying()
    local h = harness(function() return nil, "refused" end, { max_attempts = 3 })
    h.sock:connect()
    eq(h.sock:attempts(), 1, "first failure")
    h.clock.advance(600)
    eq(h.sock:attempts(), 3, "stopped at max_attempts")
    eq(h.sock:is_exhausted(), true, "exhausted flag")
    eq(h.opens, 3, "three connect attempts total")
    eq(h.clock.pending(), 0, "no timer armed after exhaustion")
    local ok = h.sock:connect()
    eq(ok, false, "connect refuses once exhausted")
end

local function test_socket_handshake_timeout_retries()
    local h = harness(accept, { handshake_timeout = 5 })
    h.sock:connect()
    eq(h.sock:state(), "connecting", "waiting for hello_ok")
    h.clock.advance(4)
    eq(h.opens, 1, "no timeout before the deadline")
    eq(h.sock:state(), "connecting", "still waiting one second before the deadline")
    h.clock.advance(1)
    eq(h.opens, 1, "the timeout itself does not reconnect")
    eq(h.sock:state(), "closed", "closed after the handshake deadline")
    truthy(h.closes >= 1, "the dead socket was closed")
    eq(h.sock:is_fatal(), false, "a timeout is not fatal")
    eq(h.clock.pending(), 1, "a backoff retry is armed instead")
    h.clock.advance(1)
    eq(h.opens, 2, "a timed-out handshake is retried after the backoff")
end

local function test_socket_socket_state_callback_opens_after_hello_ok()
    local h = harness(accept)
    h.sock:connect()
    h.sock:on_socket_state(1)
    eq(h.sock:is_open(), false, "a game-side open is not the protocol open")
    h.sock:feed(HELLO_OK)
    eq(h.sock:is_open(), true, "hello_ok opens the socket")
    h.sock:on_socket_state(0)
    eq(h.sock:state(), "closed", "socket loss closes it")
    eq(h.sock:is_fatal(), false, "socket loss is retryable")
    h.clock.advance(30)
    truthy(h.opens >= 2, "a dropped socket is retried")
end

local function test_socket_disconnect_cancels_pending_retry()
    local h = harness(function() return nil, "refused" end)
    h.sock:connect()
    eq(h.clock.pending(), 1, "a retry is armed")
    h.sock:disconnect()
    eq(h.sock:state(), "closed", "closed after disconnect")
    eq(h.clock.pending(), 0, "disconnect dropped the timer")
    eq(h.opens, 1, "one attempt only")
    h.clock.advance(600)
    eq(h.opens, 1, "a disconnected socket never reconnects")
end

local function test_socket_disconnect_cancels_an_armed_flush()
    local h = harness(accept)
    h.sock:connect()
    h.sock:feed(HELLO_OK)
    h.sock:send("queued")
    eq(h.clock.pending(), 1, "an open send armed one flush slot")
    h.sock:disconnect()
    eq(h.clock.pending(), 0, "disconnect dropped the flush slot")
    h.clock.advance(10)
    eq(#h.frames, 1, "only the hello was ever written")
    eq(h.sock:pending(), 0, "the queued frame was discarded with the socket")
end

local function test_socket_failed_hello_stays_retryable()
    local h = harness(accept)
    local written = 0
    h.sock._send_raw = function(text)
        written = written + 1
        if written == 1 then return false end
        h.frames[#h.frames + 1] = text
        return true
    end
    local ok = h.sock:connect()
    eq(ok, true, "the socket itself connected")
    eq(written, 1, "the hello was attempted")
    eq(h.sock:state(), "connecting", "a failed hello write does not open")
    h.sock:on_socket_state(1)
    eq(written, 2, "the state callback retried the hello write")
    eq(h.frames[#h.frames], '{"protocol":1,"type":"hello","data":{"token":"secret"}}',
        "the retried frame is the hello")
end

local function test_socket_without_a_scheduler_stops_instead_of_spinning()
    local opens = 0
    local sock = M.new({
        schedule = function() return false end,
        transport = {
            open = function() opens = opens + 1 return nil, "refused" end,
            close = function() end,
        },
        send_raw = function() return true end,
        on_state = function() end,
    })
    sock:connect()
    eq(opens, 1, "one attempt")
    eq(sock:is_exhausted(), true, "no scheduler means no retry loop")
    eq(sock:pending(), 0, "nothing queued")
end

local function test_socket_state_signal_cannot_shorten_the_backoff()
    local h = harness(function() return nil, "refused" end)
    h.sock:connect()
    eq(h.clock.pending(), 1, "a retry is armed at the backoff floor")
    local armed_at = h.clock.timers[1].at
    h.sock:on_socket_state(1)
    eq(h.opens, 1, "a stray state signal does not open a new attempt")
    eq(h.sock:state(), "closed", "state stays closed until the timer fires")
    eq(h.clock.timers[1].at, armed_at, "the armed retry keeps its original deadline")
    h.clock.advance(0)
    eq(h.opens, 1, "nothing reconnects before the floor elapses")
end

local function test_socket_config_precedence()
    local saved_config, saved_default = rawget(_G, "MWRC_CONFIG"), rawget(_G, "MWRC_DEFAULT_CONFIG")
    local function build(opts)
        return M.new({
            schedule = function() return true end,
            transport = { open = function() return { id = 1 } end, close = function() end },
            now = function() return 0 end,
            on_state = function() end,
            send_raw = function() return true end,
        })
    end
    local function probe()
        return table.concat({ build().host, tostring(build().port), build().token }, "|")
    end

    rawset(_G, "MWRC_CONFIG", nil)
    rawset(_G, "MWRC_DEFAULT_CONFIG", nil)
    eq(probe(), "127.0.0.1|11455|", "built-in defaults")

    rawset(_G, "MWRC_DEFAULT_CONFIG", { host = "10.0.0.2", port = 2000, token = "default-token" })
    eq(probe(), "10.0.0.2|2000|default-token", "MWRC_DEFAULT_CONFIG beats the built-in defaults")

    rawset(_G, "MWRC_CONFIG", { host = "192.168.1.9", port = 3000, token = "injected-token" })
    eq(probe(), "192.168.1.9|3000|injected-token", "MWRC_CONFIG beats MWRC_DEFAULT_CONFIG")

    local explicit = M.new({
        host = "127.0.0.9", port = 4000, token = "explicit",
        schedule = function() return true end,
        transport = { open = function() return { id = 1 } end, close = function() end },
    })
    eq(explicit.host .. "|" .. explicit.port .. "|" .. explicit.token, "127.0.0.9|4000|explicit",
        "explicit opts beat both globals")

    eq(build():url(), "ws://192.168.1.9:3000", "url reflects the winning config")

    rawset(_G, "MWRC_CONFIG", saved_config)
    rawset(_G, "MWRC_DEFAULT_CONFIG", saved_default)
end

local function test_socket_never_schedules_on_tick()
    local path = ROOT .. "/client/lua/socket.lua"
    local f = assert(io.open(path, "rb"), "socket.lua missing")
    local code = {}
    for line in f:lines() do
        if not line:match("^%s*%-%-") then code[#code + 1] = line end
    end
    f:close()
    local text = table.concat(code, "\n")
    eq(text:find("threadpool:tick", 1, true), nil, "no threadpool:tick call")
    eq(text:find(":tick%f[%W]"), nil, "no :tick method call")
    eq(text:find("%.tick%s*%("), nil, "no .tick(...) call")
    truthy(text:find(".work", 1, true) ~= nil, "the default scheduler uses threadpool.work")
    eq(text:find("os%.clock"), nil, "no os.clock")
    eq(text:find("os%.time"), nil, "no os.time")
    eq(text:find("os%.date"), nil, "no os.date")
end

local function test_socket_timeout_comes_from_the_injected_clock()
    local h = harness(accept, { handshake_timeout = 3 })
    h.sock:connect()
    eq(h.clock.pending(), 1, "the handshake deadline is a scheduled timer")
    local timer_at = h.clock.timers[1].at
    near(timer_at, 3, 1e-9, "deadline is connect time plus the timeout")
end

-- A dropped connection used to storm reconnects: default_schedule slept with
-- threadpool.wait, which yields a thread coroutine and returns NOT_IN_THREAD
-- immediately when it is not one, so the delay never happened and every retry
-- ran at once. These three cases pin the fix.
local function test_socket_drop_arms_one_delayed_retry_and_opens_nothing()
    local opens, armed, state = 0, {}, 1
    local sock = M.new({
        schedule = function(delay, cb)
            armed[#armed + 1] = { delay = delay, cb = cb }
            return { id = #armed }
        end,
        cancel = function() end,
        transport = {
            open = function()
                opens = opens + 1
                return {
                    send = function() return true end,
                    getState = function() return state end,
                }
            end,
            close = function() end,
        },
        send_raw = function() return true end,
        on_state = function() end,
    })
    sock:connect()
    sock:feed('{"protocol":1,"type":"hello_ok","data":{}}')
    eq(sock:state(), "open", "reached open")
    local opens_at_drop = opens
    state = 0
    sock:on_socket_state(0)
    eq(opens, opens_at_drop, "a drop must not reopen the socket synchronously")
    local retries = 0
    for i = 1, #armed do
        if armed[i].delay > 0 then retries = retries + 1 end
    end
    truthy(retries >= 1, "at least one delayed retry was armed")
end

local function test_socket_no_delay_primitive_exhausts_instead_of_spinning()
    local opens = 0
    local sock = M.new({
        schedule = function() return false end,
        transport = {
            open = function() opens = opens + 1 return nil, "refused" end,
            close = function() end,
        },
        send_raw = function() return true end,
        on_state = function() end,
    })
    sock:connect()
    truthy(opens < 5, "a scheduler with no delay must not reconnect in a loop, got " .. opens)
    truthy(sock:is_exhausted() or sock:attempts() <= 1, "it must stop rather than spin")
end

-- The retry delay must come from threadpool.delay, never threadpool.wait. wait()
-- yields the CURRENT thread coroutine and returns NOT_IN_THREAD straight away when
-- the caller is not one, which is exactly the case inside a work callback, so the
-- delay silently vanished and a single dropped connection stormed reconnects
-- (measured: 199-5000 open() calls) until the engine scheduler reported
-- "attempt to index local 'self' (a proto value)".
local function test_socket_default_schedule_uses_delay_not_wait()
    local original = _G.threadpool
    local records = { work = 0, wait = 0, delay = {}, queued = {} }
    _G.threadpool = {
        env = { sendprint = function() end },
        work = function(_, fn)
            records.work = records.work + 1
            records.queued[#records.queued + 1] = fn
            return true
        end,
        wait = function() records.wait = records.wait + 1 return 0 end,
        delay = function(_, timeout, fn)
            records.delay[#records.delay + 1] = timeout
            return true
        end,
        kick = function() return true end,
    }

    local sock = M.new({
        transport = { open = function() return nil, "refused" end, close = function() end },
        send_raw = function() return true end,
        on_state = function() end,
    })
    sock:connect()
    while #records.queued > 0 do
        local fn = table.remove(records.queued, 1)
        pcall(fn)
        if records.work > 50 then break end
    end

    eq(records.wait, 0, "a delayed retry must not sleep with threadpool.wait")
    truthy(#records.delay >= 1, "a delayed retry must go through threadpool.delay")
    truthy(sock:attempts() < 50, "one connect() must not fan out into a retry storm, got " .. sock:attempts())
    _G.threadpool = original
end

local function test_socket_default_schedule_without_delay_does_not_spin()
    local original = _G.threadpool
    local records = { queued = {}, work = 0 }
    _G.threadpool = {
        env = { sendprint = function() end },
        work = function(_, fn)
            records.work = records.work + 1
            records.queued[#records.queued + 1] = fn
            return true
        end,
        wait = function() return 0 end,
        kick = function() return true end,
    }

    local sock = M.new({
        transport = { open = function() return nil, "refused" end, close = function() end },
        send_raw = function() return true end,
        on_state = function() end,
    })
    sock:connect()
    local drained = 0
    while #records.queued > 0 and drained < 200 do
        pcall(table.remove(records.queued, 1))
        drained = drained + 1
    end

    truthy(sock:attempts() < 10,
        "with no delay primitive it must stop, not reconnect in a loop, attempts=" .. sock:attempts())
    _G.threadpool = original
end

local function test_socket_game_callbacks_swallow_client_errors()
    local original = _G.threadpool
    _G.threadpool = nil
    local sock = M.new({
        schedule = function() return true end,
        transport = {
            open = function()
                return { send = function() return true end, getState = function() return 1 end }
            end,
            close = function() end,
        },
        send_raw = function() return true end,
        on_state = function() error("a client bug must not reach the engine") end,
    })
    local ok = pcall(function()
        sock:connect()
        sock:on_socket_state(0)
    end)
    _G.threadpool = original
    truthy(ok, "a throwing on_state escaped into the caller")
end

-- The game reports a dropped socket from inside WebSocket::onConnectionClosed and
-- keeps using the handle after that callback returns (libengine.dll+0x7BE5C3
-- notifies, +0x7BE704 touches it again). Freeing the handle here is a
-- use-after-free in the game, so the free has to land after the callback.
local function test_socket_engine_drop_defers_the_free_past_its_callback()
    local clock = new_clock()
    local closes, closes_inside = 0, nil
    local sock = M.new({
        host = "127.0.0.1",
        port = 11455,
        token = "t",
        now = clock.now,
        schedule = clock.schedule,
        cancel = clock.cancel,
        send_raw = function() return true end,
        transport = {
            open = function() return {} end,
            close = function() closes = closes + 1 end,
        },
        on_state = function(state)
            if state == "closed" then
                closes_inside = closes
            end
        end,
    })
    sock:connect()
    sock:feed(HELLO_OK)
    eq(sock:state(), "open", "open before the engine reports the drop")
    local before = closes

    sock:on_socket_state(3)

    eq(closes_inside, before, "the handle was freed inside the engine's own callback")
    eq(sock:state(), "closed", "the drop still closed the client state")
    eq(closes, before, "the free happened synchronously, before the callback returned")

    -- Nothing the sandbox offers can schedule past this callback: work runs
    -- inline, tick is banned (it replays every frame) and delay is absent. The
    -- queued handle is therefore freed by the next open instead.
    clock.advance(0)
    eq(closes, before, "a timer freed the handle from inside the game's callback")

    local ok = sock:connect()
    truthy(ok, "the retry could not connect")
    eq(closes, before + 1, "the queued handle was never freed, so it leaks")
end

-- Without a scheduler the free cannot be pushed behind the callback. Keeping one
-- handle for the session is the cheap option; freeing it there kills the game.
local function test_socket_every_dropped_handle_is_freed_exactly_once()
    local clock = new_clock()
    local freed_count = {}
    local freed = {}
    local live
    local sock = M.new({
        host = "127.0.0.1",
        port = 11455,
        token = "t",
        now = clock.now,
        schedule = clock.schedule,
        cancel = clock.cancel,
        send_raw = function() return true end,
        transport = {
            open = function()
                live = {}
                return live
            end,
            close = function(handle)
                freed_count[handle] = (freed_count[handle] or 0) + 1
                freed[#freed + 1] = handle
            end,
        },
        on_state = function() end,
    })

    sock:connect()
    sock:feed(HELLO_OK)
    local first = live
    sock:on_socket_state(3)
    sock:connect()
    sock:feed(HELLO_OK)
    local second = live
    sock:on_socket_state(3)
    sock:connect()
    sock:feed(HELLO_OK)
    local third = live

    eq(freed_count[first], 1, "the first dropped handle was freed when the next open ran")
    eq(freed_count[second], 1, "the second dropped handle was freed when the next open ran")
    truthy(third ~= first and third ~= second, "a dropped handle was handed back out")
    eq(freed_count[third], nil, "the live handle was freed by the open that owns it")
    eq(#freed, 2, "finished drops left handles behind")
end

-- threadpool.work resumes a coroutine inline (threadpool.lua:229 -> new_thread
-- resume) while threadpool.delay appends to env.timer_list and check_timeout runs
-- it on a later frame. A scheduler built on work can therefore never move the
-- free out of the engine's callback; this pins that the drop path uses the timer.
local function test_socket_engine_drop_uses_the_game_timer_not_inline_work()
    local original = _G.threadpool
    local timers, inline = {}, 0
    _G.threadpool = {
        env = { sendprint = function() end, msec = 0, timer_list = {} },
        work = function(_, fn) inline = inline + 1 fn() return true end,
        delay = function(_, _timeout, fn)
            timers[#timers + 1] = fn
            return #timers
        end,
    }
    local closes = 0
    local sock = M.new({
        host = "127.0.0.1",
        port = 11455,
        token = "t",
        send_raw = function() return true end,
        transport = {
            open = function() return {} end,
            close = function() closes = closes + 1 end,
        },
        on_state = function() end,
    })

    sock:connect()
    sock:feed(HELLO_OK)
    local before = closes
    sock:on_socket_state(3)

    eq(closes, before, "the handle was freed inside the engine's callback")
    truthy(#timers >= 1, "nothing was queued on the game's frame timer")
    for i = 1, #timers do timers[i]() end
    eq(closes, before + 1, "the queued free never ran")
    _G.threadpool = original
end

local function test_socket_engine_drop_without_a_scheduler_keeps_the_handle()
    local closes = 0
    local sock = M.new({
        host = "127.0.0.1",
        port = 11455,
        token = "t",
        now = function() return 0 end,
        schedule = function() return false end,
        cancel = function() return true end,
        send_raw = function() return true end,
        transport = {
            open = function() return {} end,
            close = function() closes = closes + 1 end,
        },
        on_state = function() end,
    })
    sock:connect()
    sock:feed(HELLO_OK)
    local ok, err = pcall(function() sock:on_socket_state(3) end)
    truthy(ok, "the drop raised with no scheduler: " .. tostring(err))
    eq(closes, 0, "the handle was freed synchronously with nowhere to defer to")
    eq(sock:state(), "closed", "the drop still closed the client state")
end

local cases = {
    test_socket_connect_success_resets_attempts,
    test_socket_refused_attempts_grow_and_reset_on_open,
    test_socket_backoff_matches_jittered_formula,
    test_socket_failure_delays_match_schedule_no_busy_loop,
    test_socket_protocol_mismatch_is_fatal_once,
    test_socket_bad_token_is_fatal,
    test_socket_queue_flushes_at_most_once_per_slot,
    test_socket_queue_capped_while_closed,
    test_socket_max_attempts_stops_retrying,
    test_socket_handshake_timeout_retries,
    test_socket_socket_state_callback_opens_after_hello_ok,
    test_socket_disconnect_cancels_pending_retry,
    test_socket_disconnect_cancels_an_armed_flush,
    test_socket_failed_hello_stays_retryable,
    test_socket_without_a_scheduler_stops_instead_of_spinning,
    test_socket_state_signal_cannot_shorten_the_backoff,
    test_socket_config_precedence,
    test_socket_never_schedules_on_tick,
    test_socket_timeout_comes_from_the_injected_clock,
    test_socket_engine_drop_defers_the_free_past_its_callback,
    test_socket_engine_drop_uses_the_game_timer_not_inline_work,
    test_socket_engine_drop_without_a_scheduler_keeps_the_handle,
    test_socket_every_dropped_handle_is_freed_exactly_once,
    test_socket_drop_arms_one_delayed_retry_and_opens_nothing,
    test_socket_no_delay_primitive_exhausts_instead_of_spinning,
    test_socket_game_callbacks_swallow_client_errors,
    test_socket_default_schedule_uses_delay_not_wait,
    test_socket_default_schedule_without_delay_does_not_spin,
}

return cases
