# AGENTS.md — mwrc

A local remote console for the game Mini World: a WebSocket bridge that carries the
game's chat/`print` output to a terminal and carries Lua and console commands back
into the running game.

## The three parts

| Part | Language | Job |
| --- | --- | --- |
| Server | Python (`mwrc/`) | The only process that listens on a port, holds the token, loads plugins, owns the event loop and the terminal |
| In-game client | Lua (`client/`) | Runs inside the game process, hooks game events, executes Lua sent down, loads client plugins |
| Injector | C++ source (`lua_injector/`) | `Injector.exe` + `MwrcLoader.dll`; the only supported way to get the client into a running game |

Plugins are **not** in this repository. Server plugins and client plugins live in the
separate `mwrc-plugins` repository; this core ships zero plugins and must start cleanly
with an empty plugin directory. `plugin_dir` defaults to `<root>/plugins`, where `<root>`
is the repository (also for editable installs) or, after a non-editable `pip install`, the
platform data directory; it is created with one warning when missing and is never fatal.

## Layout

```
mwrc/                   server package (Python 3.11+, typed, loguru for logging)
  __init__.py           __version__ = "2.0.1" plus the re-exports AppConfig, AppContext, AppPaths, BasePlugin, get_context, init_context
  paths.py              AppPaths: root (checkout root when run from source, platform data dir when installed), config_file, log_dir, plugin_dir, state_file; MWRC_CONFIG / MWRC_LOG_DIR / MWRC_PLUGIN_DIR
  config.py             AppConfig (pydantic v2, extra="forbid"), strict load with path:line errors, write_default/ensure_token, validate_for_serve, redacted_token
  runtime.py            RuntimeSettings: effective copy of the config.json runtime keys (log_to_file/log_level/log_dir/log_format, plugin_dir, client_path_prefix, hotreload_enabled/hotreload_debounce_ms) plus CLI flag overrides
  protocol.py           Envelope (protocol/type/id/data), encode/decode, PROTOCOL_VERSION = 1, the closed ErrorCode enum, error_envelope
  context.py            AppContext (config, paths, bus, plugins, client_plugins, hotreload, state, active_client, shutdown, host_loop) + init_context/get_context
  bus.py                Bus: subscribe(event, cb) -> Handle, unsubscribe(handle), loop-safe publish
  server.py             Gateway: websockets serve(), Origin gate, token handshake, single-client supersede, frame decoding
  api.py                the ONLY module a plugin may import (twelve names, see below)
  pluginmgr.py          BasePlugin, subscribe/unsubscribe, PluginManager: discovery, manifest validation, dependency order, enable/disable/unload/reload, subscription ledger
  manifest.py           PluginManifest (closed field set, `entry`), load_manifest, min_mwrc_version check
  depresolver.py        Kahn topological sort; circular and missing dependencies are separate errors
  hotreload.py          watchfiles.awatch() task, configurable debounce (default 500 ms), batch reconciliation per plugin, unload-then-load reload, `src/lua/**/*.lua` bundle rebuild
  client_plugins.py     delivers plugin `client.lua` source to the game with LoadPlugin envelopes
  console.py            prompt_toolkit loop that races prompt_async() against context.shutdown
  cli.py                argument parsing, startup order, `--check`, graceful SIGINT/SIGTERM shutdown
  doctor.py             five-line self-check printed to stdout: config, plugin_dir, client, token, inject; 0 all pass, 1 a check failed, 2 unparseable config; `--json` emits the same facts as one object; its client probe sends `hello` with `probe: true` so it never supersedes a live game
  commands/             base.py (BaseCommand + CommandRegistry) and say, loadstring, showmsg, stop, pm, cpm, dump, help, status
  events/               base.py and chat, init, print, ListPlugins (print reassembles chunked payloads by index/total, 0- or 1-based)
client/
  lua/serialize.lua     deterministic table serializer (M.dump, M.dump_to_file)
  lua/socket.lua        connection, send queue, backoff reconnect with an injected clock seam
  lua/events.lua        eventMgr with opaque handles
  lua/pluginmgr.lua     client plugin lifecycle (OnLoad/OnEnable/OnDisable/OnUnload)
  Main.lua              wires the modules, publishes _G.MWRCClient / _G.MWRCWebSocket / _G.MWRC
  MWRCClient.lua        GENERATED bundle — never edit, rebuild instead
lua_injector/           injector + loader sources, CMakeLists.txt, README; source only
  android/              ptrace injector + lua_pcall loader for arm64 Android; source only, own README
tools/build_client.py   the client bundle builder (and its --check gate)
tests/                  unit/, integration/, lua/, fixtures/, conftest.py
docs/                   ARCHITECTURE.md, CONFIG.md, PLUGIN_API.md, PLUGIN_DEV_ZH.md, PROTOCOL.md, messages.schema.json
config.example.json     template for config.json (token empty on purpose)
NOTICE                  provenance for the two derived works
```

## One event loop, and who owns it

There is exactly one event loop. `cli.main()` enters it with `asyncio.run(...)`;
`Gateway.start()` records it as `context.host_loop` and binds the bus to it. That loop
owns:

- the WebSocket server's read/write tasks,
- bus callback dispatch,
- the hot-reload watch task,
- the terminal input loop.

Plugins are sometimes invoked from another thread (the hot-reload watcher hands work
back). `Bus.publish` is thread-safe: called off the host loop it re-enters through
`host_loop.call_soon_threadsafe`, and coroutine handlers are scheduled on the host loop.
`mwrc.api.host_loop()` returns that loop so a plugin can hop back with
`asyncio.run_coroutine_threadsafe`. Do **not** call `asyncio.get_running_loop()` in code
that may run on a worker thread; the only sanctioned read of the running loop is inside
`mwrc/bus.py`.

`commands/` and `events/` never import `mwrc.server` — they talk to the context and the
bus, which is what lets them be tested without opening a socket.

## Plugin contract: the twelve names of `mwrc.api`

`mwrc.api.__all__` is the whole public surface. Everything else in the package is internal,
including anything starting with `_`.

| Name | Shape | Job |
| --- | --- | --- |
| `BasePlugin` | class | Subclass it; discovery is by subclass, no registration call |
| `subscribe(event, callback)` | function → `Handle` | Subscribe; the handle is appended to the current plugin's `subs` ledger |
| `unsubscribe(handle)` | function | Drop the subscription and remove the handle from `subs` |
| `send(event_type, data)` | coroutine | Send one envelope to the connected client; raises `ClientNotConnectedError` with none attached |
| `send_remote_event(event_type, data)` | coroutine | Same implementation as `send`, kept under the name older plugins call |
| `host_loop()` | function | The single server loop |
| `client_connected()` | function | Read-only: is a client attached (delegates to `AppContext.client_connected`, so the two cannot drift) |
| `register_command(name, handler, *, usage="", description="")` | function → `CommandHandle` | Mount `handler(text, context)` as console command `/name`; the handle also joins the `subs` ledger, so unload removes the command |
| `CommandHandle` | class | What `register_command` returns; `.remove()` unregisters and leaves the ledger |
| `logger` | loguru logger | The only logger; no `print`, no private logger |
| `ClientNotConnectedError` | exception | Raised by `send` |
| `suppress_hot_reload()` | context manager | Writes inside the block do not trigger a reload (no-op without a watcher) |

Lifecycle: `on_load()` → `on_enable()` → (later) `on_disable()` → `on_unload()`, all
optional no-ops on `BasePlugin`. `self.enabled` is set to `True` only after `on_enable`
returns, so `on_load`/`on_enable` see `False`. `self.subs` is the loader's ledger; the
loader clears whatever is left at unload and logs
`unloading plugin <name> (subs_left=<N>)` at WARN when N > 0, versus
`loaded plugin <name> (entry=<file>, subs=<N>)` at INFO after a successful load. Both
templates are contracts — tests assert them verbatim.

Discovery: folder plugins (`manifest.json` required) and flat `<name>.py` files. A folder
wins over a flat file of the same name and the shadowed flat file is logged. `entry`
names the Python file inside the folder (`server.py` by default) and may carry a class
(`plugin.py:MyPlugin`). A plugin's live enabled state is persisted to `pluginstate.json`
under `AppPaths.root`, never written back into `manifest.json`. `set_enabled(name, True)` loads
a plugin that discovery skipped and only persists the flag when the load succeeds.

Every lifecycle hook runs inside its own try/except: one plugin's `on_disable`/`on_unload`
raising is logged and the remaining plugins still unload. `reload` purges the plugin
folder's `sys.modules` entries and bytecode caches before importing again, so a changed
sibling module or package is re-read instead of served from cache.

Hot reload identifies a plugin from its `manifest.json` (`name` + `entry`), treats any
`.py` file inside the folder as part of it, maps a deleted flat file to its stem and a
deleted folder to the loaded plugin whose folder it was, and accepts `src/lua/**` only
when `tools/build_client.py` exists. The bundle build runs in `asyncio.to_thread`.

## Where the client bundle comes from

`client/MWRCClient.lua` is generated. `tools/build_client.py` concatenates, in this fixed
order:

```
client/lua/serialize.lua → client/lua/socket.lua → client/lua/events.lua
client/lua/pluginmgr.lua → client/Main.lua
```

Each module is wrapped in its own immediately-invoked function so its `local M = {}`
stays private, and the result is bound to a local the later modules read. Every
`client/lua/*.lua` must appear in `MODULE_ORDER`; an unlisted file fails the build
instead of being silently ignored. The assembled bundle is syntax-checked with
`luac5.1 -p` **in memory**, and only a bundle that compiles is written — atomically, via
a temp file in the same directory plus `os.replace`, so an interrupted build never leaves
half a client behind.

```
python tools/build_client.py            # rebuild (same as: make)
python tools/build_client.py --check    # exit 1 if the tracked bundle is stale; never writes
```

`--check` is what CI runs; editing `client/lua/*.lua` or `client/Main.lua` without
rebuilding turns it red. `luac5.1` is required and is Lua 5.1 only: the game ships
LuaJIT 2.1, so no `goto` and no `table.unpack` (use `unpack`).

## Running it and testing it

`pip` works without uv; the entry point is installed as `mwrc`:

```bash
python -m venv .venv
.venv/bin/pip install -e .      # editable: state stays at the repo root
.venv/bin/mwrc                  # same command either way
```

For a non-editable install the entry point still runs, but `AppPaths.root` becomes the
platform data dir (`$XDG_DATA_HOME/mwrc` or `~/.local/share/mwrc`, `~/Library/Application
Support/mwrc`, `%APPDATA%\mwrc` on Windows), so config, logs, plugins and `pluginstate.json`
live there instead of the checkout. uv remains the repo's development workflow:

```bash
uv sync
uv run mwrc                     # first run writes config.json with a 43-char token, mode 0600, and prints it to stdout once
uv run mwrc doctor              # five-line self-check; 0 all pass, 1 a check failed, 2 unparseable config
uv run mwrc doctor --json       # the same report as one JSON object (for scripts/CI)
uv run mwrc doctor --show-token # the only other way to read the token in full
uv run mwrc --check             # validate config + plugin health, then exit; exit 1 on an empty token
uv run mwrc --dry-run           # same checks without importing plugin code or creating anything
```

The full token is printed with `print()` on stdout and never reaches the log sinks; log
files only ever carry `redacted_token()`. `--check` on a fresh directory still creates the
config (with a token) and announces it on stdout, but a pre-existing config with an empty
token is left untouched and makes `--check` exit 1, exactly like serving would.

```bash
uv run pytest -q                       # Python suite (unit + integration)
uv run ruff check .                    # lint
uv run ruff format --check .           # format gate
luajit tests/lua/run.lua               # pure-Lua suites under LuaJIT (the game's runtime)
python tools/build_client.py --check   # the bundle is up to date and compiles
make test                              # luac5.1 -p over all Lua + luajit + pytest
```

`tests/lua/run.lua` is dependency-free and discovers `tests/lua/test_*.lua` on its own:
`luajit tests/lua/run.lua --list` prints one case per line, and a substring argument
filters. Lua tests use a fake clock through the socket module's `now`/`schedule` seam, so
reconnect/backoff behaviour is proven without real waits.

Do not quote a test count in documentation unless it came from an actual run of that
tree; counts move with every todo and a stale number is worse than none.

## What the injector does

`lua_injector` is the only client delivery path. The retired `hotfiles` drop-a-file
channel no longer works (the game validates that directory), so injection replaced it.

`Injector.exe` starts `MwrcLoader.dll` inside the running game process with
`CreateRemoteThread(LoadLibraryW)`. The loader waits for the game's own `lua51.dll`,
resolves `luaL_loadbuffer` and friends from it, and rewrites the **import-table slots**
that point at `lua_pcall` to its own hook — no inline hooking, no edit of the game's code
section, no second VM, no second copy of `lua51.dll`. It borrows the game's existing
`lua_State`, so `threadpool`, `LuaWebSocketMgr` and `AccountManager` are all present, then
publishes `MWRC.loadstring` (the raw loader that bypasses the game's 1.61+ `loadstring`
policy layer) and restores the call slot afterwards.

Only source is published — never `Injector.exe`, `MwrcLoader.dll` or the game's
`lua51.dll`. Build it locally:

```bash
cd lua_injector
cmake -S . -B build -DCMAKE_TOOLCHAIN_FILE="$PWD/toolchain-mingw64.cmake"
cmake --build build -j
wine Injector.exe --host 127.0.0.1 --port 11455 --token <token> noace.exe
# --host/--port may be omitted for the defaults; MWRC_CONNECT_HOST/PORT/TOKEN work too
# --pid <pid> selects the target by PID; positionals then start at loader.dll
wine Injector.exe --pid <pid> --host 127.0.0.1 --port 11455 --token <token>
```

The injector's own log is `mwrc_loader.log` next to the executable.

## Console commands and built-in events

| Command | Example | Job |
| --- | --- | --- |
| `/say` | `/say hello` | Chat as the player |
| `/loadstring` | `/loadstring return 1+1` | Run Lua in the game and echo the result |
| `/loadstring -q` | `/loadstring -q return 1+1` | Same, silently |
| `/showmsg` | `/showmsg hi` | Show a message in the game chat |
| `/dump` | `/dump game.player --depth 8 --file /tmp/x.lua` | Serialize an expression; depth is clamped into 1..16, `--file` runs `dump_to_file` on the client and reports the byte count via `dump_result` |
| `/pm` | `/pm reload Echo` | load/unload/reload/enable/disable/reset a server plugin |
| `/cpm` | `/cpm list` | Same for client plugins |
| `/help` | `/help dump` | List commands, or show one command's usage |
| `/status` | `/status` | Client state, listen address, uptime, latency, plugin counts, redacted token |
| `/reload-config` | `/reload-config` | Re-read config.json: token, allowed_origins and logging settings apply live; host/port/max_message_bytes/plugin_dir/hotreload report that a restart is needed |
| `/stop` | `/stop` | Exit |

`client.disconnected` is announced for a real session end only: a superseded
connection stays silent (another client already holds the slot).

The gateway also sends a `ping` envelope every `HEARTBEAT_INTERVAL_SECONDS` and the
bundled client answers `pong` with the same `id`; the round trip shows up as
`latency:` in `/status`. A client that stops answering gets a WARN, not a silent dead
socket. Plugins normally ignore both types.

`EVENT_KINDS` is exactly `chat`, `init`, `print`, `ListPlugins`; `--check` fails if any of
them has no subscriber or any of the ten commands is missing. The gateway also publishes
`client.connected` / `client.disconnected` (`data` = `peer`) after the handshake and on
disconnect; those two are local lifecycle events, not uplink envelope types.

## Gotchas

1. All client access goes through `context.active_client`; check `client_connected()`
   before `send`, which raises `ClientNotConnectedError`.
2. One client at a time. A new connection closes the previous one with reason
   `superseded`. A `hello` carrying `"probe": true` (what `mwrc doctor` sends) is
   authenticated, answered and closed without taking the client slot.
3. The first client message must be a `hello` envelope carrying the token; comparison is
   constant-time (`hmac.compare_digest`) over UTF-8 bytes, so a non-ASCII token is
   compared rather than raising `TypeError`. A bad token or a protocol-version mismatch
   sends one error envelope and closes.
4. `allowed_origins` governs browsers only. A loopback `Origin` (`127.0.0.0/8`, `::1`,
   `localhost`) is what the game's `LuaWebSocketMgr` sends and is always accepted, as is a
   missing `Origin`; any other origin needs to be listed. The loopback test parses the
   origin host, so `http://127.0.0.1.evil.example` is still refused.
5. Reload is unload-then-load. If the new version fails to load, the plugin is gone; no
   rollback.
6. Client plugin Lua is sent as-is. The server never syntax-checks it; a mistake surfaces
   in the game.
7. The serializer must stay deterministic: no memory addresses, sorted keys, `$ref` for
   repeated tables, `$truncated` past the depth cap. `tests/unit/test_dump_contract.py`
   and the Lua suites are the guard.
