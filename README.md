# mwrc

[![CI](https://github.com/ReYueY1ng/mwrc/actions/workflows/ci.yml/badge.svg)](https://github.com/ReYueY1ng/mwrc/actions/workflows/ci.yml)
[![injector](https://github.com/ReYueY1ng/mwrc/actions/workflows/injector.yml/badge.svg)](https://github.com/ReYueY1ng/mwrc/actions/workflows/injector.yml)

在电脑上跑一个本地服务端，把迷你世界（Mini World）游戏内的 Lua 控制台变成终端里的交互窗口。
游戏里的聊天、`print` 输出、客户端插件状态实时送到终端，你在终端里敲的 Lua 和命令实时送回游戏。

它面向本地调试和插件开发。
想看某个全局表长什么样，通常只能改脚本、重启游戏、再试一遍；
想验证一段 Lua 在真实环境里能不能跑，只能在游戏里反复手改；
想把游戏里的事件接到别的程序上，又没有现成的出口。
mwrc 把这三件事合到一条通道上。
窗口是临时的、本地的、需要 token 的：游戏一关，它就不存在；
没有 token，谁也连不上。

## 它由哪几部分组成

| 部分 | 语言 | 做什么 |
| --- | --- | --- |
| 服务端 | Python | 本机上的 WebSocket 服务。收游戏事件，下发 Lua，管理插件，提供 `/` 命令 |
| 游戏内客户端 | Lua | 注入游戏进程后连接服务端，转发游戏事件，执行下发的 Lua，加载客户端插件 |
| 注入器 | C++ | `Injector.exe` + `MwrcLoader.dll`。把游戏内客户端脚本装进正在运行的游戏进程 |

三者缺一不可。
注入器负责把客户端送进游戏，它借用游戏自己的 Lua 状态，不新建虚拟机，也不加载第二份运行库，所以游戏里该有的 `threadpool`、`LuaWebSocketMgr`、`AccountManager` 一个不少。
服务端负责和你对话，它是唯一知道 token、唯一监听端口、唯一决定谁能连进来的那一方，命令解析、插件管理、日志写入都发生在这一侧。
客户端负责在游戏里落地，把接到的东西翻译成游戏能理解的事件和函数调用，再把结果打包送回服务端。

任何一环缺席，终端都只会安静地等着，不给你任何输出。
这也是排错时的第一判断：先确认到底断在哪一环，再去修那一环。

为什么要用注入这条路？游戏没有给外部程序留接口，它自己的脚本环境是封闭的，能改的只有游戏目录里那些会被加载的文件。
旧版的做法是往游戏的 `hotfiles` 目录丢一个加密脚本，等游戏自己扫描，这条路现在已删除：新版游戏开始校验那个目录，丢进去的文件不再执行，说明只留在 `docs/ARCHITECTURE.md`。

注入器换了个思路：不等游戏来读文件，而是把脚本直接送进已经在运行的进程。
游戏进程里本来就有一个可用的 Lua 状态，注入器只要拿到它，脚本就能跑。
这也是为什么本项目不需要你改游戏目录、不覆盖任何游戏文件、不装任何驱动。

## 快速开始

先确认机器上装了 Python 3.11 或更新的版本。
服务端就是一个普通的 Python 包，用 pip 安装即可：

```bash
git clone https://github.com/ReYueY1ng/mwrc.git
cd mwrc
python -m venv .venv
.venv/bin/pip install .
.venv/bin/mwrc
```

Windows 下把 `.venv/bin/` 换成 `.venv\Scripts\`。
`pip install .` 会把依赖装进这个虚拟环境；只跑服务端时，这样就够了。
项目暂不发布到 PyPI：需要安装时从仓库 `pip install .`，或者装 `dist/` 里构建好的 wheel，命令名都是 `mwrc`。

开发时也可以用 uv，它按 `uv.lock` 建环境：

```bash
uv sync
uv run mwrc
```

`mwrc` 启动服务端，它做的第一件事是看运行根目录有没有 `config.json`。
运行根目录的规则：从仓库里运行（包括 `pip install -e .`）用仓库根；pip 安装后用平台数据目录——Linux 是 `~/.local/share/mwrc`（或 `$XDG_DATA_HOME/mwrc`），macOS 是 `~/Library/Application Support/mwrc`，Windows 是 `%APPDATA%\mwrc`。
配置、日志、插件和 `pluginstate.json` 都放在这个根目录下。
如果之前用仓库模式生成过 `config.json`，改用普通 `pip install` 后默认不再读它；要沿用旧的配置和 token，就用 `MWRC_CONFIG=/旧路径/config.json` 指过去，或者用 `pip install -e .` 保持仓库根布局。

下面命令里的 `mwrc` 都指安装后的入口；用 uv 时等价于 `uv run mwrc`，仓库里没装入口时也可以用 `python -m mwrc.cli`。

运行根目录没有 `config.json` 时，首启会生成一个：字段齐全，token 随机，文件权限收紧到只有当前用户能读。
然后在控制台打印一次完整的 token。

这一行很重要。
**完整 token 只会这样出现一次**，先复制下来，再用它去注入。

不要手动 `cp config.example.json config.json`。
那个文件只是字段齐全的模板，里面的 `token` 是空字符串。
照抄它等于跳过首次启动的 token 生成，之后你手上就没有可用的 token 了。
万一真的跳过了，也不用重建：执行 `mwrc doctor --show-token` 可以把当前 `config.json` 里的值原样打印出来。

服务端启动后会一直停在控制台等待输入，这是正常的，它此时还没连上游戏。
保持这个终端开着，另开一个窗口去构建注入器：

```bash
cd lua_injector
cmake -S . -B build -DCMAKE_TOOLCHAIN_FILE="$PWD/toolchain-mingw64.cmake"
cmake --build build -j
```

产物是 `build/Injector.exe` 和同目录的 `MwrcLoader.dll`。
注入器会把同目录的 DLL 一起带进游戏，所以两个文件要放在一起，不要只拷 exe。

服务端保持运行，进入游戏的世界或编辑器，等游戏脚本环境就绪，再注入：

```bash
wine Injector.exe --token <token>
```

注入成功后，服务端控制台会出现 `client 127.0.0.1:<端口> connected` 这一行。
看到它，说明客户端进来了，token 对上了，链路两端都在线。
这时可以敲命令了：

| 命令 | 例子 | 作用 |
| --- | --- | --- |
| `/say` | `/say hello` | 以玩家身份在游戏里发一条聊天 |
| `/loadstring` | `/loadstring return 1+1` | 在游戏里执行一段 Lua，结果回显 |
| `/loadstring -q` | `/loadstring -q return 1+1` | 同上，但不回显结果 |
| `/showmsg` | `/showmsg 测试` | 在游戏聊天框里显示一条提示 |
| `/dump` | `/dump game.player` | 把某个表达式的值序列化后打印，可指定深度和落盘路径 |
| `/pm` | `/pm reload <name>` | 启停、重载服务端插件；`/pm reset <name>` 清除本地覆盖、回到清单默认 |
| `/cpm` | `/cpm list` | 启停、重载客户端插件 |
| `/help` | `/help dump` | 列出命令，或查看某条命令的用法 |
| `/status` | `/status` | 客户端在线状态、监听地址、运行时长、插件数、脱敏 token |
| `/stop` | `/stop` | 退出服务端 |

`/dump` 的输出是确定性的：同一份数据，两次执行得到逐字节相同的结果。
它不打印内存地址，重复引用的表只展开一次，之后用引用路径表示。
大对象会被深度、条数和字节数三重上限截断，末尾注明截断了多少。
加 `--depth N` 可以调深度，值会被夹到 1 到 16 之间；
加 `--file <路径>` 则让客户端把结果写到游戏能访问的位置，并回报写入的字节数。

多数人的用法是把它当成一个可以随时敲 Lua 的终端。

想确认某个 API 在真实游戏里返回什么，直接 `/loadstring return 那个函数()`，结果会回显在终端，游戏本身不显示任何东西。

想看清楚一个复杂对象的结构，用 `/dump`。它比 `print` 好用的地方在于输出确定、有深度上限、不会把循环引用打成死循环。

想把输出留下来慢慢看，`/dump <expr> --file <路径>`，客户端会写文件并告诉写了多少字节。

想定期做某件事，写一个服务端插件订阅对应事件，比在终端里反复敲可靠得多。

想把这些能力接进别的程序，就走插件仓库里那个 MCP 服务端，它把同一套能力包装成工具接口。

自己写插件先读中文的 `docs/PLUGIN_DEV_ZH.md`，英文速查表是 `docs/PLUGIN_API.md`。

如果没看到 `connected`，先去看注入器同目录的 `mwrc_loader.log`，再看服务端的 `logs/`。
两边的日志加起来，基本能定位断在哪一段。

## 常见问题

**连接被拒，日志里说 token 不匹配。** 注入时给的 token 和服务端 `config.json` 里的 `token` 必须逐字一致，多一个空格都不行。
用错了服务端会直接断开，不会降级放行，也不会给你重试的机会。
忘了 token 就往回翻首次启动的输出，或者执行 `mwrc doctor --show-token` 再打印一次，然后重新注入。

**启动时被拒绝，说 token 是空的。** 把 `config.json` 里填上 `token`，或者删掉这个键后再跑一次首启。`mwrc --check` 在已有配置 token 为空时会打一行错误并以退出码 1 结束，不会先开端口再拒每一个连接：

```
token is empty; run 'mwrc doctor' to print the generated token or set one in config.json
```

照它说的执行 `mwrc doctor --show-token`，把值填回 `token` 即可。

需要区分的是**全新目录**：那里根本没有 `config.json`，`--check` 会生成一份带 token 的配置，并把 token 打印到标准输出一次，退出码 0；只有配置文件已经存在、token 却是空的，才会拒绝。

**游戏版本 1.61 上 `loadstring` 不管用。** 从 1.61 起，游戏把 `_G.loadstring`、`load`、`loadfile`、`dofile` 换成了策略层，裸调用只接受字面量数据，编译代码会直接失败。
本项目的注入器走的是游戏自己的 `luaL_loadbuffer`，不经过那层策略，并在游戏全局挂出 `MWRC.loadstring` 供客户端和 `/loadstring` 使用。

如果你的脚本绕开它，直接调 `_G.loadstring`，就会撞上策略层返回的 `data parse root replacement is not allowed`；
换成 `MWRC.loadstring` 就正常了。
客户端插件拿到的也是同一个原生加载器，入口是 `MWRCClient.rawLoadstring`。
如果日志里出现 `MWRC.loadstring not published; global writes are blocked`，说明全局表被锁住了，此时执行下发的 Lua 会失效，但主流程还能跑。

**端口被占用。** 默认监听 `127.0.0.1:11455`，启动失败时先用 `mwrc doctor` 看端口检查那一行。

**运行中想换 token 或加来源白名单。** 不用重启：控制台敲 `/reload-config`，它重读 `config.json`，`token`、`allowed_origins` 以及 `log_rotation`/`log_retention`/`log_to_file`/`log_level`/`log_dir`/`log_format` 立即生效，下一次握手就用新 token。改 `host`、`port`、`max_message_bytes`、`plugin_dir`、`client_path_prefix` 或 `hotreload_*` 需要重启，那行会明确说哪个键没生效。
换端口有两个办法：改 `config.json` 里的 `port`，或者用 `mwrc --port <端口>` 临时覆盖。
改完端口，注入器也要跟着改：`Injector.exe --port <端口> --token <token>`。
两边不一致连不上，现象和 token 错误很像，别搞混：先对端口，再对 token。

**日志在哪。** 服务端默认写到运行根目录下的 `logs/`：仓库模式是仓库根，pip 安装后是平台数据目录（见快速开始）。日志按 `log_rotation` 轮转（默认 `10 MB`），按 `log_retention` 保留（默认 `14 days`）；日志级别、格式、是否写文件以及目录分别在 `config.json` 的 `log_level`、`log_format`、`log_to_file`、`log_dir` 里配置，环境变量 `MWRC_LOG_DIR` 仍可覆盖目录。
注入器自己的日志在同目录的 `mwrc_loader.log`，排查注入问题时先看它：

- `attached to pid` 说明 DLL 已经进去了；之后没有下文，说明游戏的 `lua51.dll` 还没出现，先进游戏世界再注入一次。
- `armed, waiting for the game script environment` 说明钩子装好了，等游戏再调用一次 Lua。
- `[payload] payload ok` 说明脚本跑起来了。
- `[payload] payload error` 说明脚本自己报错，后面跟着 traceback。

**注入之后什么都没发生。** 最常见的原因是注入太早，游戏的脚本环境还没加载，先进一个世界或编辑器，等一会儿再注入。
其次是 loader 和客户端位数不一致，现在的客户端是 64 位，用 64 位工具链构建。
第三种是同一路径重复注入，系统只会把引用计数加一，DllMain 不会重跑，用 `--fresh` 让注入器换一个模块名再注入。

**命令敲进去没反应。** 先确认服务端控制台上有没有 `client ... connected`，没有就是客户端根本没进来，和你敲的命令无关。
再看注入器日志的最后几行。
脚本报错只会记日志，不会抛回游戏主循环，也不会在终端里显示。
如果注入器说 `error: no loaded module imports lua_pcall from lua51.dll`，通常是注入太早，或者客户端架构和 loader 不一致。

**支持哪些游戏版本和系统。** 注入器针对 64 位客户端构建，现代版本的游戏都是 64 位。1.61 起的 `loadstring` 策略层已经适配。服务端就是普通的 Python 程序，装好 Python 3.11+ 的系统都能跑，uv 只是开发时的可选工具。
注入器本身只能在 Windows 上注入，因为在 Linux 或 macOS 上跑游戏需要 wine，而注入要走 Windows 的进程加载机制，所以文档里的示例用 `wine Injector.exe`。

**改了客户端源码，游戏里还是旧行为。** 客户端是构建出来的单文件，不是直接加载 `client/lua/` 下的源码。
改完要跑 `python tools/build_client.py`，再重新注入。

**想先确认环境没问题，再做别的。** 跑 `mwrc doctor`。
它按固定五行输出：配置文件路径、插件目录和插件数、客户端在线状态、脱敏后的 token、以及一条可以直接抄走的注入命令。
五项全过退出码是 0，任何一项失败是 1，配置根本解析不了是 2。
脚本里可以只看退出码，不用去解析文本；需要可解析输出时加 `--json`，拿到一份结构相同的 JSON。

**想从别的机器连进来。** 把 `host` 从 `127.0.0.1` 改成那块网卡的地址，防火墙放行 `port`，注入时用同一组 `--host`、`--port`、`--token`。
不建议把 `host` 设成 `0.0.0.0` 之后又开着 `allow_unauthenticated_loopback`，那等于把窗口完全敞开。

**游戏更新之后注入失败。** 先看注入器日志停在哪一步。
如果停在 `attached to pid` 之后，多半是新版客户端的 `lua51.dll` 换了加载时机，进世界之后再试一次。
如果报 `no loaded module imports lua_pcall`，那是导入表的结构变了，本项目需要跟着适配，不是你的操作问题。

**想在两台机器上分别用。** 每台机器各自生成自己的 `config.json` 和 token，不要共用一份。token 是这台机器上这个服务端的钥匙，换台机器就该换一把。

**能不能把 token 写进启动脚本里省事。** 可以，用 `MWRC_CONNECT_TOKEN` 环境变量比写在命令行里安全一点，至少不会出现在进程列表里。
但无论哪种写法，都别把带 token 的脚本提交进版本库，也别贴进截图。

## 插件怎么装

服务端和客户端插件都在另一个仓库：[mwrc-plugins](https://github.com/ReYueY1ng/mwrc-plugins)。
把它 clone 到任意位置，然后设置 `MWRC_PLUGIN_DIR` 环境变量指向那个 checkout。

插件目录默认是运行根目录下的 `plugins/`（仓库模式是仓库根，pip 安装后是平台数据目录），目录不存在时启动会创建它并打一条警告，不会因为没插件而拒绝启动。

插件需要第三方 Python 包时，必须装进**运行 mwrc 的同一个环境**，装到系统里随便一个 Python 是不生效的。
插件目录里通常只有一种依赖声明：有 `pyproject.toml` 就把插件目录本身装进去，依赖会一起解析；只有 `requirements.txt` 时才按文件装。

```bash
# mwrc 跑在 uv 管理的 .venv 里（uv sync / uv run mwrc）
uv pip install --python .venv -e <插件目录>                  # pyproject.toml
uv pip install --python .venv -r <插件目录>/requirements.txt  # requirements.txt

# mwrc 跑在普通 venv 里
.venv/bin/pip install -e <插件目录>
.venv/bin/pip install -r <插件目录>/requirements.txt

# mwrc 由 pipx 安装
pipx runpip mwrc-console install -e <插件目录>
pipx inject mwrc-console -r <插件目录>/requirements.txt
```

`--python .venv` 要指向真正运行 mwrc 的那个环境；不要在插件目录里单独 `uv sync`，那会建出另一个 mwrc 不会使用的 `.venv`。
两个文件都有时以 `pyproject.toml` 为准；插件声明了可选依赖组时，按插件自己的 README 装对应 extra，例如 `pip install -e '<插件目录>[gui,tui]'`。
Windows 下把 `.venv/bin/` 换成 `.venv\Scripts\`。

mwrc 不会替你读取或安装这些文件，manifest 里的 `dependencies` 也只表示插件之间的加载顺序依赖。
插件目录本身会被加到 `sys.path` 首位，所以插件自带的本地模块可以直接 import；装完依赖后重启一次 mwrc 最稳妥。
仓库里每个插件都是自带 `manifest.json` 的文件夹，放进插件目录，下次启动就会被发现；
热重载也会在你改动文件时接住。

插件之间可以声明依赖，加载顺序由拓扑排序决定，成环或缺依赖会在启动时直接报错，而不是跑一半才崩。
启用状态存在本地，不写回插件的 `manifest.json`，所以启停插件不会弄脏插件仓库。
热重载按插件名去抖，一次保存只触发一次重载，走的是先卸载再加载，旧订阅会先被清掉。

插件契约、清单字段和 `mwrc.api` 的公开接口见 `docs/PLUGIN_DEV_ZH.md`（中文，带完整例子）与 `docs/PLUGIN_API.md`（英文速查），自己写插件时先读其中一篇。
有些插件会改动游戏本身的行为，它们默认禁用，文档里也不介绍用途，是否需要自己判断。

## 安全模型

服务端默认只监听 `127.0.0.1`，不对外开端口。
想改 `host` 需要你自己承担后果：把 `127.0.0.1` 改成 `0.0.0.0` 的那一刻，这个窗口就从本机变成了局域网，token 成了唯一的一把锁。

每个连接必须先发对 token，服务端用定长比较校验，错一次就断开。
token 没有默认值，也没有内置口令，每次首启都是随机的 43 个字符，文件权限 `0600`。

浏览器来源走白名单。
`allowed_origins` 只用来额外放行**非回环**的 `Origin`：列表为空时，来自外部站点的握手在握手前就被回 403，连不完整的握手都不会发生；
游戏客户端的引擎层 WebSocket 每次都发回环 `Origin`（`http://127.0.0.1:<端口>`），这种回环来源和不带 `Origin` 的握手始终接受。
这是把浏览器当成威胁模型的结果：浏览器里 `evil.example` 的页面只能报自己的源，伪造不出回环地址。
判定回环是解析 `Origin` 的主机名，不是字符串前缀，`http://127.0.0.1.evil.example` 依旧被拒。
需要让某个非回环的本地网页工具连进来时，把它的源写进 `allowed_origins`。

token 只有两种读法：首次启动时在控制台打印的那一次，以及之后执行 `mwrc doctor --show-token`。
日志和 `mwrc doctor` 的默认输出只显示前 4 位，后面用省略号盖住，所以截屏或贴日志不会漏出完整值。

`allow_unauthenticated_loopback` 默认 `false`，只有显式改成 `true` 才允许回环无 token 启动。
这是为了让你做一次性实验时不必配 token，代价是同一台机器上的任何程序都能连上来，实验结束记得改回去。

注入器除了网络连接之外不主动做别的事。
它不改游戏文件，不写注册表，也不往游戏目录里放任何东西。
它在游戏进程里的动作只有两件：借用游戏的 Lua 状态编译一段脚本，然后把自己改过的调用槽位恢复原状。
脚本跑完，它就从游戏的调用链上退场，不在后台驻留。
注入器只改导入表里的调用槽位，不做 inline hook，也不改游戏的代码段。

mwrc 不是外挂，也不替你做任何游戏内决策。它只提供通道和工具，用不用、怎么用由你决定。

它不改游戏协议。客户端和服务端之间走的是自己的 JSON 信封，游戏本身看到的东西和平时一样。

它不接管输入输出。游戏照常运行，聊天照常显示，注入失败也不会让游戏崩溃，最坏的结果是日志里多一行错误。

它不常驻。服务端是你手动起的进程，注入器跑完就退，客户端脚本跟着游戏进程走，游戏关掉就没了。

## 目录结构

```
mwrc/                 服务端 Python 包
  paths.py            路径根与目录解析
  config.py           配置模型、首启生成、token 校验
  protocol.py         消息信封与错误码
  context.py          全局上下文
  bus.py              事件总线
  server.py           WebSocket 服务、握手、Origin 检查
  api.py              插件唯一可导入的公开接口
  pluginmgr.py        服务端插件发现、加载、启停、热重载
  manifest.py         插件清单解析
  depresolver.py      插件依赖排序
  hotreload.py        文件监听
  client_plugins.py   客户端插件投递
  console.py          终端命令循环
  commands/           内置 / 命令
  events/             内置事件处理器
  cli.py              命令行入口
  doctor.py           自检
client/               游戏内客户端 Lua
  lua/                序列化器、socket、插件管理、事件
  Main.lua            入口，由构建脚本拼成单文件
lua_injector/         注入器源码与构建文件
tools/                构建脚本
tests/                Python 与 Lua 测试
docs/                 架构、配置、协议与插件文档（含中文插件开发指南 PLUGIN_DEV_ZH.md）
```

服务端只有 `mwrc/api.py` 这一层是给插件用的。
插件不该导入 `mwrc.server` 之类的内部模块，也不该碰带下划线的名字。

`docs/ARCHITECTURE.md` 讲模块边界和一次消息的完整往返，`docs/CONFIG.md` 讲每个配置键，`docs/PROTOCOL.md` 讲消息格式，`docs/PLUGIN_DEV_ZH.md` 是中文插件开发指南。
`config.json` 是你自己的配置，不进版本库；`config.example.json` 是它的模板，两者字段一致。

## 开发

```bash
python -m venv .venv
.venv/bin/pip install -e . pytest pytest-asyncio ruff
.venv/bin/pytest
.venv/bin/ruff check .
luajit tests/lua/run.lua
python tools/build_client.py
```

用 uv 的话，环境安装换成 `uv sync`，测试和 lint 换成 `uv run pytest` / `uv run ruff check .`。

第一条跑 Python 测试，覆盖配置、总线、协议、服务端和插件管理。
第二条做静态检查，代码风格和常见错误都在这一层拦住。
第三条跑 Lua 侧的纯 Lua 单元测试，用 LuaJIT 解释器，和游戏里的运行时一致。
最后一条把 `client/lua/` 下的模块按固定顺序拼成注入用的单文件客户端，并用 `luac5.1 -p` 做语法检查。

当前共 395 个 Python 测试。
其中一部分靠 `luajit` 和 `luac5.1` 才能跑，没有这两个解释器它们会静默跳过而不是报错，
所以这两个工具是跑测试的前提；CI 装了它们，并且在出现这类跳过时直接判失败。

Lua 侧只支持 Lua 5.1 语法，要能跑在 LuaJIT 2.1 上，不要用 `goto`，也不要用 `table.unpack`。
改动客户端源码后必须重新构建，否则注入的仍是旧产物；
构建脚本走临时文件加原子替换，不会留下半个文件。

写代码前先读一遍 `docs/ARCHITECTURE.md`，那里讲了模块边界和事件循环的所有权，能避免你在错误的线程里调异步接口。

插件代码只从 `mwrc.api` 导入。导入 `mwrc.server` 或者碰带下划线的名字，短期能用，下次内部重构就会断。

提交前跑一遍上面四条命令。CI 用的是同一组，本地绿了线上基本也绿。

调试时先跑 `mwrc doctor`。
它会检查配置能否解析、端口是否空闲、插件目录是否存在、客户端是否在线，任何一项失败都会以非零退出；
加 `--json` 得到同一份事实的机器可读版本，适合塞进脚本或 CI。
`mwrc --check` 做启动前的校验然后退出，适合放进脚本里当门禁。注意它会真的执行插件的 `on_enable`（和一次无端口的启动等价），所以不要假设它完全没有副作用。
需要既只见校验、又绝不导入插件代码的门禁时，用 `mwrc --dry-run`：它只读配置与清单（字段、`entry` 是否存在、`min_mwrc_version`、依赖能否排序），不执行任何插件代码，也不创建目录。

换配置文件用 `--config <路径>` 或 `MWRC_CONFIG`；日志目录和插件目录优先写入 `config.json` 的 `log_dir` / `plugin_dir`，也可以用环境变量 `MWRC_LOG_DIR` / `MWRC_PLUGIN_DIR` 覆盖。
`hotreload_enabled`、`hotreload_debounce_ms`、`log_level`、`log_format`、`log_to_file`、`client_path_prefix` 同样是 `config.json` 里的正式配置项，不再只能靠环境变量。
命令行参数优先于环境变量，环境变量优先于 `config.json` 里的值。

配置是严格的。新版如果删了某个键，旧 `config.json` 里的残留会让启动直接报错，并指出文件名和行号。
照着报错删掉那一段就行，不是坏了。

客户端和服务端的协议版本是 `PROTOCOL_VERSION = 1`，握手时逐条校验信封里的 `protocol` 字段，不一致就拒连并说明要求与收到的版本。`config.json` 里的 `protocol_version` 只用于 `doctor` 的自检提示，不改变握手校验值。
升级时两边一起换，不要只更新一半。

插件也要跟着核。清单里的 `min_mwrc_version` 写的是它能接受的最低版本，低于它就别启用。

## 许可与免责声明

本项目以 MIT 许可发布，全文见 `LICENSE`，派生来源记录在 `NOTICE`。

mwrc 是一个非官方工具，与迷你世界的游戏厂商没有任何隶属或授权关系。
它把一个加载器注入游戏进程，用途仅限本地调试和插件开发。
它不提供任何绕过反作弊的能力，也不宣称具备这种能力，任何关于它可以规避检测的说法都不是本项目的立场。

是否使用、如何使用由你决定。
请自行遵守游戏的服务条款以及所在地区的法律法规。
因使用本工具导致的账号或数据问题，作者不承担责任。
