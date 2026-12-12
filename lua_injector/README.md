# lua_injector

把 MWRC 客户端 payload 注入**正在运行的**迷你世界客户端，并在游戏自己的 Lua 状态里执行。
这是 MWRC 唯一受支持的客户端投递方式：旧版 `hotfiles` 通道已删除，因为游戏现在会校验那份文件，
它已不再可用。

仓库只发布源码，不发布任何二进制，也不附带游戏的 `lua51.dll`：注入器必须在本地自行编译。

安卓（arm64）没有 `lua51.dll`，也不能依赖 Frida，走的是另一套机制，见
[`android/README.md`](android/README.md)：`ptrace` 附着后在目标上下文里 `dlopen` 一个 loader，
loader 给 `liblibGameApp.so` 的**两份**映射各打一条 4 字节 `b` 钩住 `lua_pcall`，
payload 交给 `threadpool.work` 跑一次，然后把入口恢复原字节。本文其余部分只讲 Windows。

## 为什么不能新建 VM

旧版（已被删除的 `release/`、`build32/` 产物）有三个致命问题：

| 问题 | 后果 |
| --- | --- |
| 产物是 32 位 PE（`i686-w64-mingw32` 编译） | 现在的客户端是 x64（`noace.exe`、`lua51.dll` 都是 PE32+），32 位 DLL 进不去 |
| `luaL_newstate()` 自建一个干净 VM | 这个 VM 里没有 `threadpool`、`LuaWebSocketMgr`、`AccountManager`、`cjson`，MWRC 客户端一行都跑不动 |
| 在游戏进程里再跑一套 VM，且没有任何异常边界 / 清理 | 脚本对游戏全局的每次访问都是 nil 索引，错误直接落在游戏进程里 |

现在改成**借用游戏自己的 `lua_State`**：不新建 VM、不加载第二份 `lua51.dll`、不 `lua_close()`。
x64 是唯一的构建目标；32 位工具链文件和 `build32/`、`release/` 产物都已经从仓库中移除。

## 工作原理

1. `Injector.exe` 用 `CreateRemoteThread(LoadLibraryW)` 把 `MwrcLoader.dll` 塞进游戏进程。
2. loader 等 `lua51.dll` 出现，从里面 `GetProcAddress` 拿到 `luaL_loadbuffer` 等符号。
3. loader 枚举进程内所有模块，把**导入表里指向 `lua_pcall` 的槽位**改成自己的钩子
   （只改 IAT，不 inline hook，不改游戏代码段，不改 lua51 的导出表）。
4. 钩子在**原函数返回之后**才动作，此时不会破坏游戏正在用的栈帧。
5. 每次被调用时先探测 `_G.threadpool.tick` / `threadpool.env` / `LuaWebSocketMgr` / `AccountManager`，
   四个齐全才认为"这是游戏脚本环境"；为省开销每 16 次 `lua_pcall` 才探测一次。
6. 第一次判定就绪时：把 payload 编成一个 chunk，用 `threadpool.work` 交给一个工位线程执行一次
   （`work` 不可用时当前帧内联执行），然后把自己装的所有 IAT 槽位恢复原值，永久退出。

**不能用 `threadpool.tick`**：它只往 `env.frame_callback` 里塞一条记录，`threadpool:update` 每帧都会
把整张表重放一遍，所以 tick 回调会以每秒几十次的频率一直执行，只有 `threadpool:kick(seq)` 才会摘掉。
用它跑 payload 等于把 MWRCClient / 客户端插件反复加载（每帧重连一次 WebSocket）。

7. 结果写到 `mwrc_loader.log`，`Injector.exe` 同时把它 stream 到控制台。

payload 外面包了一层 `xpcall` + `debug.traceback`，脚本报错只会记日志，不会把异常抛进游戏主循环。
loader 不会 `FreeLibrary` 自己：`MWRC.loadstring` 那个 C 闭包指着本模块的代码，卸载会悬空。

## 连接参数怎么进来

注入的进程不是注入器启动的，继承不到注入器的环境变量，所以连接参数通过两条路径进入游戏 VM：

1. `Injector.exe` 把 `--host/--port/--token` 写成一个小的 `mwrc_connect.json`，放在 loader 同目录；
2. loader 读它，在 C 侧用 `lua_createtable` 建一张 Lua 表，通过 `lua_pcall` 的 varargs 交给 boot chunk；
3. boot chunk 在**编译 payload 之前** `rawset(_G, 'MWRC_CONFIG', cfg)`；`cfg` 为 nil 时回落到
   `{host='127.0.0.1', port=11455, token='', protocol=1}`。

连接值从不做字符串拼接进 Lua 源码，所以 token 里出现引号、换行或 `]]` 都只是普通数据。

```bash
# 显式传参（优先级最高）
wine Injector.exe --host 127.0.0.1 --port 11455 --token <token> noace.exe

# 或者用环境变量当默认值
export MWRC_CONNECT_HOST=127.0.0.1
export MWRC_CONNECT_PORT=11455
export MWRC_CONNECT_TOKEN=<token>
wine Injector.exe
```

优先级：**命令行 > 环境变量 > 默认值**。

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `MWRC_CONNECT_HOST` | `127.0.0.1` | 服务器地址（`--host`） |
| `MWRC_CONNECT_PORT` | `11455` | 服务器端口（`--port`） |
| `MWRC_CONNECT_TOKEN` | 空 | 服务器 token（`--token`） |
| `MWRC_INJECT_PID` | 空 | 目标进程 PID（`--pid` 的环境默认值；仅在没有进程名位置参数时生效） |
| `MWRC_CONNECT_CONFIG` | `<loader目录>/mwrc_connect.json` | 连接参数文件的位置；注入器写、loader 读 |
| `MWRC_INJECT_SCRIPT` | `<loader目录>/inject.lua` | payload 路径（`--script`） |
| `MWRC_LOADER_LOG` | `<loader目录>/mwrc_loader.log` | 执行日志 |
| `MWRC_LOADER_WAIT_MS` | `120000` | loader 等 `lua51.dll` 出现的最长时间 |
| `MWRC_INJECT_WAIT_MS` | `30000` | 注入器注入后等 payload 结果的时间（`--wait-ms`） |

payload 里这样读：

```lua
local cfg = _G.MWRC_CONFIG or { host = '127.0.0.1', port = 11455, token = '', protocol = 1 }
```

`mwrc_connect.json` 里是明文 token，和 token 本身一样敏感：它写在 loader 同目录，注入完成后可以自己删掉，
也不要把该目录里的任何东西提交进 git。

## 1.61 的 `loadstring` 策略层

1.61 起 `luascript/init.lua` 把 `_G.loadstring` / `load` / `loadfile` / `dofile` 换成了策略层，
裸调用 `loadstring` 走 `strict_expr` 分支，只接受字面量数据，编译真正的代码会直接返回：

```
data parse root replacement is not allowed at byte 57
```

所以任何"用 `loadstring` 编译脚本正文"的路径在 1.61 上都会死在第一步。
原生 `luaL_loadbuffer` / `luaL_loadstring` 没有被策略接管，本 loader 走的正是原生路径：

- boot chunk 用 loader 自己 `GetProcAddress` 出来的 `luaL_loadbuffer` 编译 payload，不走 `_G.loadstring`；
- loader 在跑 payload 之前把它以 `MWRC.loadstring` 挂到游戏全局，签名与原生一致：
  `MWRC.loadstring(code [, chunkname]) -> chunk | nil, err`。

如果全局表被锁、`MWRC.loadstring` 挂不上，日志里会出现
`MWRC.loadstring not published; global writes are blocked`，此时客户端插件与 `/loadstring` 会失效（主流程仍可跑）。

## 构建

需要 `cmake` 和 `x86_64-w64-mingw32-gcc`（Debian/Ubuntu 上是 `gcc-mingw-w64-x86-64`）。
**`-DCMAKE_TOOLCHAIN_FILE` 必须给绝对路径**：cmake 拿它相对构建目录解析，相对路径会报
`Could not find toolchain file`。

```bash
cd lua_injector
cmake -S . -B build -DCMAKE_TOOLCHAIN_FILE="$PWD/toolchain-mingw64.cmake" && cmake --build build -j
```

产物：`build/Injector.exe`、`build/MwrcLoader.dll`（`build/` 已被 `.gitignore` 忽略，任何 `*.exe`/`*.dll` 都不会进 git）。
换成从仓库根目录构建时对应的是：

```bash
cmake -S lua_injector -B lua_injector/build \
      -DCMAKE_TOOLCHAIN_FILE="$PWD/lua_injector/toolchain-mingw64.cmake"
cmake --build lua_injector/build -j
```

CI 把构建目录放在 `$RUNNER_TEMP` 下（见 `.github/workflows/injector.yml`），仓库里永远不会出现二进制。

## 使用

```bash
# 游戏进入世界/编辑器中之后
wine Injector.exe                    # 交互式：列出候选进程 + 选 DLL
wine Injector.exe noace.exe          # 默认找同目录 MwrcLoader.dll
wine Injector.exe noace.exe MwrcLoader.dll

# 按 PID 选择（多开或进程名重名时）；位置参数从 loader 开始
wine Injector.exe --pid 12345
wine Injector.exe --pid 12345 MwrcLoader.dll

# 真实用法：把客户端 payload 拷成 inject.lua，再带连接参数注入
cp client/MWRCClient.lua build/inject.lua
wine Injector.exe --port 11455 --token <token> noace.exe
wine Injector.exe --port 11455 --token <token> --pid 12345
```

`--pid` 与进程名二选一：给出 `--pid` 后不再按名字查找，位置参数从 `loader.dll` 开始
（`Injector.exe --pid 12345 [loader.dll] [payload.lua]`）。交互模式也接受直接输入 pid。
默认值可由 `MWRC_INJECT_PID` 提供；显式位置参数里的进程名（命令行）优先于环境变量。

仓库里默认的 `scripts/inject.lua` 是一个只读自检脚本：它不连服务器，只通过 `threadpool.env.sendprint`
回报 `_VERSION`、`threadpool.env`、`LuaWebSocketMgr` 是否就绪，用来确认"已经进到游戏 VM 里、环境齐全"。
先跑它，确认没问题再换 `MWRCClient.lua`。

## 同一个游戏进程里再注入一次

`LoadLibraryW` 对**同一路径**只会把引用计数 +1，DllMain 不会再跑，所以原样再执行一次
`Injector.exe` 什么也不会发生（实测日志 mtime 不变，payload 不会重跑）。要让 payload 再跑一次，
必须让系统认为这是另一个模块 —— 也就是换一个文件名。

`Injector.exe` 会自己处理：注入前先 `EnumProcessModulesEx` 看目标进程里有没有同名模块，
有的话就拷一份 `MwrcLoader_2.dll`（已存在就顺延到 `_3`、`_4`…）再注入：

```bash
wine Injector.exe                       # 第一次：直接注入 MwrcLoader.dll
wine Injector.exe                       # 第二次：自动提示并换用 MwrcLoader_2.dll
wine Injector.exe --fresh               # 无论是否已加载，都先拷贝副本再注入
```

副本与主 DLL 是同一份字节，所以它同样读 `<副本目录>/inject.lua` 和 `mwrc_connect.json`。想换脚本就直接改
`inject.lua` 内容，不用改文件名 —— 每一次注入都会重新读。

注意：

- 每次注入都会在游戏里**再跑一遍 payload**。MWRCClient 开头会先 `disconnect` 旧的
  `MWRCWebSocket` 再重连，所以旧连接不会悬空；但客户端插件和事件监听会跟着重装一次。
  想彻底干净就重启游戏再注入。
- 副本会一直留在磁盘上（几百 KB）。不用了直接删，不影响已在进程里运行的那份。
- 已经注入过的进程里，旧 loader 的 `lua_pcall` hook 在 payload 跑完就恢复了，所以不会跟新副本打架。

## 排错

`mwrc_loader.log` 里的第一条线索基本就能定位：

| 日志 | 含义 |
| --- | --- |
| `attached to pid N` 之后没有下文 | DLL 已加载，但 `lua51.dll` 还没出现，先进游戏世界再注入 |
| `WriteProcessMemory 失败 (5)` | 目标进程和 wineserver 不在同一个 Proton/pressure-vessel namespace；用 Lutris/Steam 的 Proton 启动项启动游戏，不要在宿主机直接 `wine noace.exe` 后再注入 |
| `config ... unreadable; using defaults` | 没有 `mwrc_connect.json`，用的是 `127.0.0.1:11455` 和空 token |
| `error: no loaded module imports lua_pcall from lua51.dll` | 注入太早（游戏还没加载 `lua51.dll` 的导入方），或客户端架构和 loader 不一致 |
| `armed, waiting for the game script environment` 之后停住 | 钩子装好了但游戏没再调用 `lua_pcall`；切进任意一个世界/编辑器即可 |
| 之后出现 `gave up after 5 minutes without a script environment` | 5 分钟内没等到脚本环境，钩子自动全部恢复，游戏不受影响 |
| `[payload] payload error: ...` | payload 自己报错，带 traceback；`luaL_loadbuffer` 失败也会打印原因 |
| `[payload] payload ok` | 已成功执行 |

日志里的 token 只显示前 4 位，完整值不会写进日志。

## 自测

`tests/` 下有一个最小宿主，用来在**没有游戏进程**的情况下验证 loader 的完整链路。
它链接**本机的**游戏 `lua51.dll`（不随仓库分发、不能提交），所以 `tests/run.sh` **不进 CI**；
CI 只跑普通构建（`MwrcLoader.dll` + `Injector.exe`，见 `.github/workflows/injector.yml`）。
没有装游戏的机器上 `run.sh` 会以退出码 2 说明原因，而不是把构建判成失败。

```bash
bash lua_injector/tests/run.sh --check-only   # 只解析 DLL 并打印路径，退出 0
bash lua_injector/tests/run.sh                # 完整跑一遍：建 implib → 构建宿主 → wine 注入
bash lua_injector/tests/run.sh --keep         # 保留临时目录和 wine prefix 排查用
```

`--check-only` 按这个顺序找 x64 的 `lua51.dll`（只认 `PE32+`）：
`$MWRC_LUA51_DLL` → `$TMPDIR/mwrc-161/lua51.dll` → `$STEAM_COMPAT_INSTALL_PATH/lua51.dll`
→ 在 `$MWRC_GAME_SEARCH_ROOTS` 下 `find`（默认 `~/miniworld:/run/media/$USER/miniworld`，
设了这个变量就替换掉默认值，所以指向一个空目录就等于模拟“没装游戏”）。
显式给了 `MWRC_LUA51_DLL` 就是它，不会悄悄回落到别的副本；
想测你自己那份游戏，把 `MWRC_LUA51_DLL` 指到它的 `lua51.dll` 即可，路径随便放在哪都行。找不到时：

```
error: game lua51.dll not found; install Mini World or set MWRC_LUA51_DLL
```

搜索里扫到的非 x64 副本会被忽略，免得选错架构；而明明用 `MWRC_LUA51_DLL` 指了一个 PE32（32 位）
`lua51.dll`，`--check-only` 会直接报错退出（退出码 2）而不是悄悄跳过——32 位 DLL 撑不起 x64 的 loader，
必须换一份 PE32+ 的副本。

`run.sh` 的临时构建树和 wine prefix 都建在 `${TMPDIR:-/tmp}/mwrc-injector-*` 里，跑完删掉：
仓库里不会出现 implib、`*.a`、`*.exe`、`*.dll`，也不会碰真实游戏目录和用户自己的 wine prefix。
它自己等价于下面这套手工命令：

```bash
python3 scripts/gen_implib.py <游戏目录>/lua51.dll /tmp/lua51.def
x86_64-w64-mingw32-dlltool -d /tmp/lua51.def -l /tmp/liblua51.a -m i386:x86-64
cmake -S lua_injector -B /tmp/mwrc-injector-host \
      -DCMAKE_TOOLCHAIN_FILE="$PWD/lua_injector/toolchain-mingw64.cmake" \
      -DMWRC_BUILD_TEST_HOST=ON -DMWRC_LUA51_IMPLIB=/tmp/liblua51.a
cmake --build /tmp/mwrc-injector-host -j
```

`gen_implib.py` 只产出 `.def`，必须再过一次 `dlltool` 才有能链接的 `.a`（实测 325 个导出 → 251 KB）。

### 两个场景

宿主会建一个带 `threadpool` / `LuaWebSocketMgr` / `AccountManager` 的 `lua_State`，然后每 100ms 调一次
`lua_pcall`，和游戏的行为一致。

1. **`payload_count.lua`**：每次执行打一条 `payload run #N`。断言宿主输出里 `payload run #1`
   **恰好一次**、`payload run #` 总数也是 **1**，并且 loader 日志里 `[payload] payload ok` 与
   `[payload] payload ran on a threadpool worker` 各一次。这是 `8afe30f` 那个回归的守卫。
2. **`payload_config.lua`**：断言 `_G.MWRC_CONFIG` 在游戏 VM 里可见（`host` / `port` / `protocol` /
   `token_len` 来自 `--port 11461 --token abcd1234` 的注入值，证明参数不是硬编码），`MWRC.loadstring`
   能编译代码，并且把它摘掉之后 payload 得到 `nil, err` 的**报告**、不抛异常。结果同时写进
   `payload_cfg.out`，`run.sh` 从 VM 外面断言这个文件，所以「payload 崩了」不可能被误判成通过。

`host_setup.lua` 里的 `threadpool` 是照游戏 `luascript/threadpool.lua` 实现的：`tick` 只往
`env.frame_callback` 里追加，`update` 每帧重放整张表。`host_tick.lua` 每轮都调一次 `update`，所以
"每帧回调"这种 bug 会直接暴露：把 loader 的 `threadpool.work` 临时改成 `threadpool.tick`，场景 1
会报 `found 35`（实测 35 条 `payload run #`），而不是只报一条。

`tests/host_setup_161.lua` 是 `host_setup.lua` 的 1.61 版：它保留了原生 `loadstring`，然后装上和 1.61 一样的策略层
（含同一条报错文本），用来复现"策略层拒绝编译"的场景。配合 `payload_loadstring.lua` 可以验证
`MWRC.loadstring` 在策略层之下依然能编译代码、并把语法错误按 `nil, err` 返回：

```bash
cp tests/host_setup_161.lua /tmp/mwrc-161/
cp tests/payload_loadstring.lua /tmp/mwrc-161/inject.lua
# 宿主: TestHost.exe host_setup_161.lua host_tick.lua
# 注入: wine Injector.exe TestHost.exe MwrcLoader.dll
```

期望输出：

```
[sendprint] global loadstring -> nil / data parse root replacement is not allowed at byte 57
[sendprint] MWRC.loadstring -> true / 42
[sendprint] syntax error path -> nil / broken:1: unexpected symbol near '<eof>'
```

在 wine 里跑宿主时，`TestHost.exe` 是动态链接的 mingw 运行时，需要把
`libgcc_s_seh-1.dll`、`libstdc++-6.dll`、`libwinpthread-1.dll` 一起放在同目录，否则 loader 报
`status c0000135`（找不到 DLL；用 i686 的副本则报 `c000007b`）。这三个必须是 **x86_64** 的那套，
`/usr/x86_64-w64-mingw32/bin/` 下有，`run.sh` 会自己找到并拷过去。
`Injector.exe` 和 `MwrcLoader.dll` 是 `-static` 的，不需要。

注入后想确认连接参数真的进了游戏 VM，写一个一行的探针当 payload 就行：

```lua
local cfg = _G.MWRC_CONFIG
threadpool.env.sendprint(string.format('host=%s port=%s', tostring(cfg.host), tostring(cfg.port)))
```

