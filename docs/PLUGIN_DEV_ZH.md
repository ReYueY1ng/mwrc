# 插件开发指南

这篇是写给要自己写插件的人的中文手册。它讲清楚三件事：服务端插件和客户端插件分别是什么、
两者怎么通信、哪些 API 有兼容承诺。

线路格式的权威说明在 `docs/PROTOCOL.md`，配置项在 `docs/CONFIG.md`，模块分层在
`docs/ARCHITECTURE.md`。英文的接口速查表在 `docs/PLUGIN_API.md`，本篇与它内容一致，
但例子更多、更偏“照着做”。

## 一、先弄清两种插件

mwrc 的插件分两半，可以只写一半，也可以两边都写。

| | 服务端插件 | 客户端插件 |
| --- | --- | --- |
| 语言 | Python 3.11+ | Lua 5.1（游戏跑在 LuaJIT 2.1 上） |
| 跑在哪 | mwrc 服务端进程 | 游戏进程里 |
| 入口 | `manifest.json` 里的 `entry`，默认 `server.py` | 同目录的 `client.lua` |
| 能力 | 订阅事件、发消息给客户端、注册控制台命令、读写本地文件 | 读写游戏内状态、调用游戏函数、回发消息给服务端 |
| 生命周期 | `on_load` → `on_enable` → `on_disable` → `on_unload` | `OnLoad` → `OnEnable` → `OnDisable` → `OnUnload` |
| 声明 | `type` 为 `server` 或 `both` | `type` 为 `client` 或 `both` |

`type` 决定服务端会加载哪一半：

- `server`：只当 Python 插件加载，不下发 Lua。
- `client`：只把 `client.lua` 下发给游戏，服务端不实例化 Python 类。
- `both`：两半都加载，通常用私有消息在两边对话。

一条消息的完整往返大致是：

```
游戏事件 ──▶ client.lua ──chat──▶ server.py ──私有请求──▶ client.lua ──私有回包──▶ server.py
```

最小可运行示例在 `examples/echo-plugin`，它就是一个 `both` 插件。

## 二、目录与清单

一个文件夹插件至少两个文件：

```
plugins/MyPlugin/
  manifest.json
  server.py     # type 含 server 时必需
  client.lua    # type 含 client 时提供
```

`manifest.json` 的字段是闭合的，多写一个未知键这个插件就会被判无效：

```json
{
  "name": "MyPlugin",
  "type": "both",
  "description": "一句话说明这个插件做什么",
  "version": "1.0.0",
  "author": "你的名字",
  "dependencies": [],
  "enabled": true,
  "min_mwrc_version": "2.0.1",
  "entry": "server.py"
}
```

| 字段 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- |
| `name` | 是 | — | 插件身份，`/pm`、日志、状态文件都用它。不能为空或纯空白 |
| `type` | 否 | `both` | `server` / `client` / `both` |
| `description` | 否 | `""` | 给人看的一句话 |
| `version` | 否 | `1.0.0` | 插件自己的版本，不影响加载 |
| `author` | 否 | `""` | 作者 |
| `dependencies` | 否 | `[]` | 依赖的其他插件名，按拓扑序加载 |
| `enabled` | 否 | `true` | 初始启用状态；本地启停记录优先 |
| `min_mwrc_version` | 否 | `""` | 要求的最低核心版本，空串表示不限制 |
| `entry` | 否 | `server.py` | 文件夹内的 Python 文件，可写成 `plugin.py:MyPlugin` 指定类 |

`entry` 只能是文件夹内的文件名，带 `/`、`\` 或写成 `.`、`..` 都会被拒。冒号左边是带扩展名的完整文件名，
不是模块名。同名冲突时文件夹插件优先于同名的 `.py` 单文件插件，被盖住的那个会在日志里留一条 WARN。

也支持单文件插件：直接把 `Foo.py` 放进 `plugin_dir`，等价于 `type: "server"`、`entry` 就是它自己、
没有任何依赖。单文件没有客户端一半。

### 第三方依赖

插件是普通 Python 模块，由 mwrc 进程直接加载，`import` 解析的是**运行 mwrc 的那个解释器**。
插件目录通常自带一种依赖声明：`pyproject.toml` 或 `requirements.txt`。装进同一个环境：

```bash
# mwrc 跑在 uv 管理的 .venv 里
uv pip install --python .venv -e <插件目录>
uv pip install --python .venv -r <插件目录>/requirements.txt

# mwrc 跑在普通 venv 里
.venv/bin/pip install -e <插件目录>
.venv/bin/pip install -r <插件目录>/requirements.txt

# mwrc 由 pipx 安装
pipx runpip mwrc-console install -e <插件目录>
pipx inject mwrc-console -r <插件目录>/requirements.txt
```

有 `pyproject.toml` 时装目录本身，只有 `requirements.txt` 时才用 `-r`；两者都有时以 `pyproject.toml` 为准。
`--python .venv` 指向真正运行 mwrc 的环境；在插件目录里单独 `uv sync` 建出的 `.venv` 不会被 mwrc 使用。
装到系统里别的 Python 不会生效。mwrc 不会读取或安装这些文件，
`manifest.json` 里的 `dependencies` 只表示插件之间的加载顺序依赖，不是 Python 包依赖。
插件目录会被加到 `sys.path` 首位，所以插件自带的本地模块可以直接 import。
所有服务端插件共享一个解释器，没有版本隔离：两个插件要求同一个包的不同大版本时会互相冲突。

## 三、服务端插件

### 3.1 最小的服务端插件

```python
from mwrc.api import BasePlugin, logger, subscribe


class MyPlugin(BasePlugin):
    def on_enable(self) -> None:
        subscribe("chat", self.on_chat)

    def on_chat(self, data: dict) -> None:
        logger.info(f"[MyPlugin] {data.get('playername')}: {data.get('message')}")
```

放进 `plugin_dir`（默认运行根目录下的 `plugins/`，仓库模式是仓库根，pip 安装后是平台数据目录），启动会看到：

```text
loaded plugin MyPlugin (entry=server.py, subs=1)
```

这一行是契约，模板逐字是 `loaded plugin <name> (entry=<file>, subs=<N>)`。
`subs` 是这个插件当前活跃的订阅数，数字对不上就是订阅没生效。

### 3.2 生命周期

| 方法 | 什么时候调用 | 你该做什么 |
| --- | --- | --- |
| `on_load()` | 模块导入、实例化之后 | 建状态。此时插件可能还是禁用状态 |
| `on_enable()` | `on_load` 之后，且插件处于启用状态 | 订阅事件、注册命令、开始工作 |
| `on_disable()` | 被禁用，或卸载前的收尾 | 停后台任务，退订 |
| `on_unload()` | 从加载器彻底移除 | 释放文件、线程、连接 |

四个方法都可选。`on_load` 和 `on_enable` 里 `self.enabled` 都是 `False`，因为它在 `on_enable` 成功返回后
才被置为 `True`；别拿它判断“我正在启用”。

一个订阅放哪里很重要：放 `on_load` 的话，被禁用的插件也会占着订阅。推荐的写法是订阅放 `on_enable`，
`on_disable` 里退订。

`on_load` 失败会让整个插件加载失败；`on_enable` 失败会回滚这个插件在这一轮建立的订阅，插件保持未加载。
一个插件抛异常不会拖垮其他插件：每个生命周期方法都被单独兜住，失败只记日志。

`BasePlugin` 上的公开属性：

| 属性 | 说明 |
| --- | --- |
| `name` | 清单里的名字 |
| `subs` | 加载器维护的句柄账本，不要手工往里塞 |
| `manifest` | 解析后的清单对象 |
| `folder` | 插件所在目录；单文件插件是 `plugin_dir` 本身 |
| `context` | 运行时上下文 |
| `enabled` | 是否启用成功 |

### 3.3 十五个公开名字

插件只从 `mwrc.api` 导入。`mwrc.api.__all__` 就是全部公开接口：

```python
from mwrc.api import (
    BasePlugin,
    ClientNotConnectedError,
    CommandHandle,
    RequestCancelledError,
    RequestTimeoutError,
    client_connected,
    host_loop,
    logger,
    register_command,
    send,
    send_remote_event,
    send_request,
    subscribe,
    suppress_hot_reload,
    unsubscribe,
)
```

| 名字 | 作用 |
| --- | --- |
| `BasePlugin` | 插件基类，子类即被发现 |
| `subscribe(event, callback)` | 订阅事件，返回句柄，同时记进 `subs` |
| `unsubscribe(handle)` | 退订并从 `subs` 里摘掉 |
| `send(event_type, data)` | 协程，给当前客户端发一条信封 |
| `send_remote_event(event_type, data)` | 与 `send` 等价，保留旧名字 |
| `send_request(event_type, data, *, timeout_seconds=5.0)` | 协程，发请求并等客户端用同一个 `id` 回包，返回 `{"type", "id", "data"}` |
| `RequestTimeoutError` | `send_request` 超时抛的异常 |
| `RequestCancelledError` | `send_request` 等待中客户端断线抛的异常 |
| `host_loop()` | 服务端唯一的事件循环 |
| `client_connected()` | 只读判断当前有没有客户端 |
| `register_command(name, handler, *, usage="", description="")` | 注册控制台命令 |
| `CommandHandle` | `register_command` 的返回值，`.remove()` 撤销 |
| `logger` | 全局 loguru logger，不要用 `print` |
| `ClientNotConnectedError` | `send` 在没有客户端时抛的异常 |
| `suppress_hot_reload()` | 上下文管理器，块内写文件不触发重载 |

除此之外的模块、属性、带下划线的名字都不算公开接口，随时可能变。

### 3.4 订阅与回调

回调可以是同步函数，也可以是协程函数：

```python
def sync_handler(data: dict) -> None: ...


async def async_handler(data: dict) -> None:
    await send("something", {"ok": True})
```

同步回调在发布事件的线程里执行；异步回调交给服务端的事件循环调度。
回调里的异常会被总线记进日志，不会冒到发消息的一方。

内置事件有四个；另有两个网关发布的生命周期事件，列在后面：

| 事件 | 字段 | 含义 |
| --- | --- | --- |
| `chat` | `uin`、`playername`、`message`、`msgtype` | 游戏里有人说话 |
| `init` | `uin`，可选 `os` | 客户端连上并报到 |
| `print` | `tag`、`level`、`message`，可选 `chunk` | 游戏侧输出 |
| `ListPlugins` | `plugins` | 客户端回报插件状态 |
| `client.connected` | `peer` | 客户端连上并完成握手 |
| `client.disconnected` | `peer` | 会话真正结束：对端关闭、读循环出错或服务端停止；被另一个客户端顶替时不发 |

除了这四个，任何 `type` 是字符串的上行信封都会以同名事件发布一次。这正是插件私有消息的用法：
客户端发 `{"type": "MyRequest", "data": {...}}`，服务端 `subscribe("MyRequest", handler)` 就能收到。

另外有两个不属于“上行信封”的生命周期事件：`client.connected` 与 `client.disconnected`，
`data` 里只有 `peer`（`host:port`）。需要知道游戏什么时候上线的插件订阅它们即可，不必轮询
`client_connected()`。被另一个连接顶替的那个客户端不会发 `client.disconnected`（否则插件会在
`client_connected()` 为真时被告知“断开”），真正的会话结束（对端关闭、出错、服务端停止）才会发。
注意 `--check` 也会执行 `on_enable`，但不会开端口，所以这两个事件在 `--check` 期间不会触发。

`print` 有个细节：总线交给订阅者的是原始 `data`，带 `chunk` 的分片不会被预先拼好。需要完整文本就自己
按 `chunk.index` / `chunk.total` 拼；内置日志处理器会拼，但那是它自己的事。

### 3.5 发送消息

```python
from mwrc.api import client_connected, logger, send


async def notify(text: str) -> None:
    if not client_connected():
        logger.info("no client attached")
        return
    await send("showmsg", {"message": text})
```

`send` / `send_remote_event` 在没有客户端时抛 `ClientNotConnectedError`。先判断再发，等于把异常变成一条日志。
在同步回调里要发消息，用 `host_loop()` 把协程交回主循环：

```python
import asyncio

from mwrc.api import host_loop


def from_sync(data: dict) -> None:
    asyncio.run_coroutine_threadsafe(send("showmsg", {"message": "hi"}), host_loop())
```

### 3.6 注册控制台命令

```python
from mwrc.api import BasePlugin, register_command


class Exporter(BasePlugin):
    def on_enable(self) -> None:
        self.command = register_command(
            "exportblocks",
            self.export,
            usage="/exportblocks [文件名]",
            description="导出附近方块数据",
        )

    async def export(self, text: str, context) -> None:
        logger.info(f"exporting to {text or 'default'}")

    def on_disable(self) -> None:
        self.command.remove()
```

`handler(text, context)` 的 `text` 是命令名之后剩下的原文，没参数就是空串。同步和协程函数都行。
注册返回的句柄会被记进 `subs`，所以就算 `on_disable` 忘了 `remove()`，卸载插件时也会自动回收，
不会留下一个指向已卸载插件的命令。

命令名会和内置命令抢同一个命名空间。重名只在清单声明了 `commands.override` 权限时才允许，否则
`register_command` 抛 `PermissionError`，命令不注册。即便如此也建议用插件自己的前缀。

### 3.7 写文件与热重载

插件往 `plugin_dir` 里写文件会触发热重载，等于自己把自己重启一遍。用 `suppress_hot_reload()` 包住：

```python
from mwrc.api import suppress_hot_reload

with suppress_hot_reload():
    (self.folder / "cache.json").write_text("{}", encoding="utf-8")
```

没有热重载在跑时它什么也不做，不需要判断。

热重载会监听插件目录里的任何 `.py`、`manifest.json`、`client.lua`，以及 `src/lua/**`。
是否开启、事件合并窗口分别由 `config.json` 的 `hotreload_enabled` 和 `hotreload_debounce_ms` 配置。
重载前会清掉这个插件目录下已导入的 Python 模块和字节码缓存，所以改一个被 `import` 的辅助模块也会生效。
重载是“先卸载再加载”，新版本加载失败插件就没了，不会退回旧版本。

## 四、客户端插件

### 4.1 最小客户端插件

`client.lua` 返回一张表，生命周期方法都挂在表上：

```lua
local M = {}

function M:OnLoad()
    self.client = _G.MWRCClient
end

function M:OnEnable()
    self.handle = self.client.eventMgr:addEvent("MyRequest", function(payload)
        self.client.sendRemoteEvent("MyReply", { ok = true })
    end)
end

function M:OnDisable()
    self.client.eventMgr:removeEvent("MyRequest", self.handle)
    self.handle = nil
end

function M:OnUnload()
    self:OnDisable()
end

return M
```

必须兼容 Lua 5.1：不要用 `goto`，也不要用 `table.unpack`（用 `unpack`）。

### 4.2 客户端能用的东西

客户端插件拿到的全局入口是 `_G.MWRCClient`：

| 成员 | 作用 |
| --- | --- |
| `eventMgr:addEvent(name, fn)` | 订阅一个下行类型，返回句柄 |
| `eventMgr:removeEvent(name, handle)` | 退订 |
| `eventMgr:triggerEvent(name, payload)` | 手动触发（一般不用） |
| `sendRemoteEvent(name, data)` | 给服务端发一条信封，`data` 会放进 `data` 键 |
| `sendPrint(text, level)` | 发一条 `print` 回控制台 |
| `sendPrintWithTag(tag, text, level)` | 带 tag 的 `print` |
| `dump(value, opts)` | 用确定性序列化器把值转成文本；userdata 和 table 默认带 `$meta` 元表（`opts.meta=false` 关闭，通过 `debug.getmetatable` 读取），userdata 和 table 在 `tolua.type` 可用时输出 `$tolua` 类型名，tolua 的 `tolua_ubox` 只输出条目数 |
| `dump_to_file(value, path, opts)` | 同上，把结果写进游戏能访问的文件，返回 `path, nil, bytes` 或 `nil, err` |
| `load_dump(text)` | 把 `dump` 的文本重读回表，`$ref` 还原成真实共享的引用（失败返回 `nil, err`） |
| `send_dump(value, opts)` | 把值序列化后以 `print`（tag 为 `dump`）发给服务端，超长自动分片；`/dump` 用的就是它 |
| `rawLoadstring(source)` | 原生加载器，绕过 1.61+ 的策略层 |
| `pluginMgr` | 客户端插件管理器 |
| `set_tick_pump(spec)` | 调节 `LuaWebSockettick` 补帧频次：数字为固定每帧次数（`0` 关闭），字符串为 `"auto"` / `"fixed"` / `"off"`，表可设置 `mode`、`ticks`、`target_hz`、`min_ticks`、`max_ticks`、`boost_hz`、`boost_ms`；返回当前状态，非法参数返回 `nil, err` |
| `get_tick_pump()` | 查看当前补帧配置和运行统计：`mode`、`ticks`、`target_hz`、`boost_hz`、`boost_ms`、`frame_ms`、`effective_ticks`、`boosted`、`calls`、`registered` |

下行消息到达时，`Main.lua` 先 `unwrap` 出 `data` 再交给处理器。所以处理器收到的 `payload` 通常是
`data` 里的内容；如果你写的是兼容两种形状的代码，`local payload = message.data or message` 更稳妥
（仓库里的示例就是这么写的）。

补帧默认是自动模式：按 `target_hz`（默认 960 次/秒）结合测得帧间隔换算成每帧调用次数，
在大帧收发后按 `boost_hz`（默认 3840）临时提升 `boost_ms`（默认 500 ms），并把每帧次数限制在
`min_ticks`~`max_ticks`（默认 1~256）。也可以直接调：

```lua
-- 控制台 /loadstring 或客户端插件里
MWRCClient:set_tick_pump(32)                   -- 固定每帧 32 次
MWRCClient:set_tick_pump({ target_hz = 1920 }) -- 动态模式改目标频次
MWRCClient:set_tick_pump(0)                    -- 关闭补帧
return MWRCClient:get_tick_pump()
```

初始化值也可以放在 `_G.MWRC_CONFIG.pump`（表）或 `_G.MWRC_CONFIG.pump_ticks`（数字）里。

发消息一律用 `sendRemoteEvent`，它已经替你包好信封：

```lua
self.client.sendRemoteEvent("EchoReply", { echo = "hello" })  -- 线上 {"type":"EchoReply","data":{"echo":"hello"}}
```

不要再自己包一层 `data`，否则服务端收到的是 `{"data": {"echo": ...}}`。

### 4.3 客户端生命周期与失败

| 方法 | 时机 |
| --- | --- |
| `OnLoad()` | chunk 加载、返回表之后立刻 |
| `OnEnable()` | `OnLoad` 之后 |
| `OnDisable()` | 被禁用 |
| `OnUnload()` | 被卸载 |

`OnLoad` 抛错会让这个客户端插件加载失败；`OnEnable` 抛错会先调一次 `OnDisable` 再判失败。
两者失败都只在游戏侧通过 `print` 回到控制台，服务端不会替你做语法检查——`client.lua` 写错了，
错误出现在游戏里那一行 `[ClientPluginMgr]` 的 print 里。

### 4.4 客户端插件怎么送达

服务端在收到 `init` 之后把 `type` 含 `client` 且启用的插件的 `client.lua` 原文下发给游戏。
热重载改到 `src/lua/**` 时，如果插件目录里有 `tools/build_client.py`，会先构建出 `client.lua` 再下发。

游戏内的文件路径由 `plugin_path` 告诉插件：Windows 客户端配 Linux 服务端时，服务端会自动补 `Z:/` 前缀，
插件用 `self.plugin_path`（或清单里的目录）拼资源路径即可。

## 五、服务端与客户端对话

私有消息不需要登记，信封的 `type` 不限制取值，`data` 由两边自己约定。一次典型的往返：

服务端：

```python
from mwrc.api import BasePlugin, client_connected, send, subscribe


class Ping(BasePlugin):
    def on_enable(self) -> None:
        subscribe("PingReply", self.on_reply)

    async def on_chat(self, data):
        if client_connected():
            await send("Ping", {"n": 1})

    def on_reply(self, data):
        logger.info(f"pong {data.get('n')}")
```

客户端：

```lua
function M:OnEnable()
    self.handle = _G.MWRCClient.eventMgr:addEvent("Ping", function(payload)
        _G.MWRCClient.sendRemoteEvent("PingReply", { n = payload.n })
    end)
end
```

下行 `Ping` 会被 `Main.lua` 分发到客户端的 `Ping` 处理器；上行 `PingReply` 会被服务端当成同名事件
发布，服务端订阅的就是它。

## 六、启停、状态与排错

### 6.1 启停

控制台命令：

| 命令 | 作用 |
| --- | --- |
| `/pm list` | 列出已加载的服务端插件 |
| `/pm load <名字>` | 加载 |
| `/pm unload <名字>` | 卸载 |
| `/pm reload <名字>` | 重载（先卸载再加载） |
| `/pm enable <名字>` | 启用；没加载的话会顺带加载 |
| `/pm disable <名字>` | 禁用并释放订阅 |
| `/cpm <load\|unload\|reload\|enable\|disable\|list> [名字]` | 客户端插件对应操作 |
| `/reload-config` | 重读 `config.json`，只应用能在线生效的键 |
| `/pm reset <名字>` | 清除本地启停覆盖，回到清单默认 |

启用状态存到运行根目录的 `pluginstate.json`，不写回 `manifest.json`。禁用的插件在启动时会被跳过；
`/pm enable` 会把状态写回并**立即加载**它，无需再敲一次 `/pm load`。

如果 `on_enable` 抛异常导致加载失败，这次启用不会写进状态文件，下次启动不会再无谓地重试一次。

### 6.2 日志里常见的样子

| 现象 | 日志 |
| --- | --- |
| 正常加载 | `loaded plugin <name> (entry=<file>, subs=<N>)` |
| 卸载时还有订阅没收 | `unloading plugin <name> (subs_left=<N>)` |
| 清单有未知字段 | `skipping plugin folder <name>: ... (field '<键>')` |
| `entry` 文件不存在 | `skipping plugin folder <name>: entry '<文件>' does not exist` |
| 没有 `BasePlugin` 子类 | `failed to load plugin <name>: no BasePlugin subclass ...` |
| 导入时抛异常 | `failed to load plugin <name>: <文件> raised ...` |
| 生命周期方法抛异常 | `plugin <name>.<hook> failed` 加 traceback，其余插件不受影响 |
| 核心版本不够 | `failed to load plugin <name>: plugin ... requires mwrc >= ...` |

### 6.3 排错顺序

1. `mwrc --check`：校验配置和插件健康，退出码 0 表示至少所有内置事件和命令都在。
2. `/help`：列出当前所有命令；`/help <命令>` 看用法。
3. `/status`：客户端是否在线、监听地址、运行时长、插件数量、脱敏 token。
4. 看 `logs/` 里这个插件的日志行，对照上面那张表。
5. 客户端一半的问题看游戏里 `[ClientPluginMgr]` 的 print，服务端控制台会收到。

## 七、安全与边界

- 插件运行在服务端进程里，能做主进程能做的一切：读文件、开连接、注册命令。只装你信任的插件。
- 客户端插件运行在游戏进程里，能调用游戏函数。它拿到的是原生加载器，能执行任意 Lua。
- 不要把 token 写进插件源码或日志。插件能通过 `context.config` 读到它，但没有任何理由打印它。
- 插件不要导入 `mwrc.server`、`mwrc.hotreload` 或任何带下划线的名字；这条边界是下次重构不把你弄坏的前提。
- 需要门面上没有的能力，先考虑这是不是核心该多给一个公开接口，而不是绕过门面。
