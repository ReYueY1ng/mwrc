# 插件接口

这一篇讲服务端插件：怎么写、能调用什么、加载器保证什么。
线路格式见 `docs/PROTOCOL.md`，配置项见 `docs/CONFIG.md`，模块边界见 `docs/ARCHITECTURE.md`。

服务端插件是 Python 模块，只能通过 `mwrc.api` 这一个门面跟核心打交道。
门面上有十二个名字，除此之外都不算公开接口。

## 最小插件

文件夹插件，两个文件：

```text
plugins/Echo/
  manifest.json
  server.py
```

```json
{
  "name": "Echo",
  "type": "server",
  "version": "1.0.0",
  "description": "把收到的聊天原样打回去"
}
```

```python
from mwrc.api import BasePlugin, logger, subscribe


class Echo(BasePlugin):
    def on_load(self) -> None:
        subscribe("chat", self.on_chat)

    def on_chat(self, data: dict) -> None:
        logger.info(f"[Echo] {data.get('playername')}: {data.get('message')}")
```

放进 `plugin_dir`（默认运行根目录下的 `plugins/`：仓库模式是仓库根，pip 安装后是平台数据目录），下次启动就会看到。
启动日志里会出现这样一行：

```text
loaded plugin Echo (entry=server.py, subs=1)
```

这一行是契约，不是随手写的日志：`entry` 是实际加载的文件名，`subs` 是这个插件当前活跃的订阅数。

插件跑在 mwrc 进程里，第三方包必须装进运行 mwrc 的同一个环境：uv 用 `uv pip install --python .venv ...`；插件有 `pyproject.toml` 时装目录本身（`-e <插件目录>`），只有 `requirements.txt` 时用 `-r`。pipx 对应 `pipx runpip` / `pipx inject`。manifest 的 `dependencies` 只表示插件间依赖，不声明 Python 包。
模板逐字是 `loaded plugin <name> (entry=<file>, subs=<N>)`，改动它等于改动契约。
如果某个订阅不生效，先看这一行的数字对不对。

## 生命周期

加载一个插件分三步，禁用和卸载再走另外两步。

| 阶段 | 时机 | 你要做什么 |
| --- | --- | --- |
| `on_load()` | 模块被导入、实例化之后立刻 | 建状态、订阅事件 |
| `on_enable()` | 紧接着 `on_load`，前提是插件处于启用状态 | 开始真正干活 |
| `on_disable()` | 用户禁用，或卸载前的收尾 | 停掉后台工作 |
| `on_unload()` | 从加载器里彻底移除 | 释放外部资源（文件、线程、连接） |

四个方法都是可选的，`BasePlugin` 里给了空实现，覆写你要用的那几个就行。

`BasePlugin` 上有这些公开属性：

| 属性 | 类型 | 说明 |
| --- | --- | --- |
| `name` | `str` | 插件名，取自清单 |
| `subs` | `list[Handle]` | 这个插件通过 `subscribe` 建立、还没撤销的订阅 |
| `manifest` | `PluginManifest` | 解析后的清单 |
| `folder` | `Path` | 插件所在目录；单文件插件是 `plugin_dir` 本身 |
| `context` | `AppContext` | 运行时上下文 |
| `enabled` | `bool` | 当前是否启用 |

`subs` 是加载器给你维护的账本，不要自己往里塞。
`mwrc.api.subscribe` 把新句柄追加进去；从插件自己的生命周期方法里调用 `mwrc.api.unsubscribe`，它会顺手把句柄从 `subs` 里摘掉。
它存在的原因是让"忘了退订"这件事可观测：卸载时如果还有剩，日志会以警告级别写

```text
unloading plugin Echo (subs_left=2)
```

看到这一行就说明有地方漏了 `unsubscribe`。

两个实现细节值得知道，因为它们决定了上面那个数字怎么算：

- 在插件生命周期之外调用 `unsubscribe(handle)`，总线上的订阅确实被撤销了，但句柄不会被从任何 `subs` 列表里摘掉——那时候加载器不知道这个句柄属于谁。所以那个数字只反映"生命期内自己摘的"，跨作用域退订会让它偏大。
- `on_disable` 期间摘掉的句柄会反映到 `subs_left` 上：`on_disable` 里退了两条，`subs_left` 就少 2。
  之后加载器仍会把剩下的全部清空，所以"卸载后 `subs` 是空的"是恒成立的，`subs_left` 只是那一刻的快照。

顺序上有一件事值得记住：`self.enabled` 是在 `on_enable` **返回之后**才被置为 `True` 的，所以 `on_load` 和 `on_enable` 里读到的都是 `False`。
别在这两个方法里拿 `self.enabled` 做判断——它描述的是"已经启用成功"，不是"正在启用"。
`on_enable` 抛异常的话，加载器会记一条异常日志、清掉这个插件已建立的订阅，并把这次加载当成失败：
插件不在 `loaded` 里，这次启用也不会写进 `pluginstate.json`（所以下次启动不会反复重试一个坏插件）。
日志里的样子是 `plugin <name>.on_enable failed` 加一段 traceback。
`on_disable` / `on_unload` 抛异常不会中断关停：每个钩子单独兑住异常并记日志，其余插件照常卸载。

## `mwrc.api` 的十五个名字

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

| 名字 | 形态 | 做什么 |
| --- | --- | --- |
| `BasePlugin` | 类 | 插件基类。子类即被发现，不需要注册 |
| `subscribe(event, callback) -> Handle` | 函数 | 订阅一个事件名。句柄同时记进当前插件的 `subs` |
| `unsubscribe(handle)` | 函数 | 撤销订阅，并从 `subs` 里摘掉 |
| `send(event_type, data)` | 协程 | 往当前客户端发一条信封；没有客户端时抛 `ClientNotConnectedError` |
| `send_remote_event(event_type, data)` | 协程 | 与 `send` 同一个实现，名字保留了旧插件的叫法 |
| `send_request(event_type, data, *, timeout_seconds=5.0)` | 协程 | 发一条带 `id` 的信封并等待客户端回带同一个 `id` 的回包，返回 `{"type", "id", "data"}`；超时抛 `RequestTimeoutError`，断连抛 `RequestCancelledError` |
| `RequestTimeoutError` | 异常类 | `send_request` 等不到回复时抛它 |
| `RequestCancelledError` | 异常类 | `send_request` 等待期间客户端断线时抛它 |
| `host_loop()` | 函数 | 返回服务端唯一的那个事件循环 |
| `client_connected()` | 函数 | 只读地报告当前有没有客户端连着；不会发消息，也不抛异常 |
| `register_command(name, handler, *, usage="", description="")` | 函数 | 把 `handler(text, context)` 注册成控制台命令 `/name`，返回一个句柄 |
| `CommandHandle` | 类 | `register_command` 的返回值；`remove()` 撤销这条命令注册 |
| `logger` | loguru logger | 全局日志。不要 `print`，也不要自己造一个 |
| `ClientNotConnectedError` | 异常类 | `send` 在没客户端时抛它 |
| `suppress_hot_reload()` | 上下文管理器 | 在这段代码里写文件不会触发重载 |

`subscribe` 的回调可以是同步函数，也可以是协程函数。
同步的在发布它的那个线程里直接跑；协程的交给宿主循环调度，异常由总线记日志，不会冒到调用方。

`subscribe` 在插件生命周期之外调用不会报错，但会打一条警告：`subscribe('<event>') outside a plugin lifecycle; handle is untracked`。
句柄照样能用，只是没人替你记账，卸载时也不会自动清掉。

`send_remote_event` 和 `send` 完全等价，选哪个看可读性。

`suppress_hot_reload` 用在"插件自己会往 `plugin_dir` 里写文件"的场景：

```python
from mwrc.api import suppress_hot_reload

with suppress_hot_reload():
    (self.folder / "cache.json").write_text("{}", encoding="utf-8")
```

没有热重载在跑时，它退化成一个什么都不做的空上下文，不需要判断环境。

### 控制台命令

插件可以把自己的功能挂到控制台上，不需要碰内置命令：

```python
from mwrc.api import register_command


class LightFinder(BasePlugin):
    command = None

    def on_enable(self) -> None:
        self.command = register_command(
            "exportblocks",
            self.on_export,
            usage="/exportblocks [filename]",
            description="导出附近方块数据到文件",
        )

    async def on_export(self, text: str, context) -> None:
        filename = text.strip() or None
        ...

    def on_disable(self) -> None:
        if self.command is not None:
            self.command.remove()
            self.command = None
```

`handler` 收到的 `text` 是命令名之后剩下的那一整段原文（`/exportblocks a.json` 传的就是 `"a.json"`，没参数就是 `""`），第二个参数是 `AppContext`。同步函数和协程函数都可以；返回值不参与任何判断。

三条约束：

- 命令名会和内置命令抢同一个命名空间。重名只在清单声明了 `commands.override` 时允许，否则 `register_command` 抛 `PermissionError`。用插件自己前缀是最省事的做法。
- 没有命令注册表时（比如 CLI 还没启动就调用了）`register_command` 抛 `RuntimeError`，不会静默失败。插件在 `on_enable` 里注册是安全的，加载发生在 CLI 建好注册表之后。
- 推荐仍在 `on_disable` 里 `remove()`，这会让 `subs_left` 保持为 0。不过 `register_command` 返回的句柄也会进 `subs` 账本，
  所以即使忘了 `remove()`，卸载插件时命令也会被自动回收，不会把处理函数永久留在控制台上。

### 不要碰的东西

- 不导入 `mwrc.server`。里面有当前连接、网关和关闭逻辑，是核心的内部状态，签名随时会变。
- 不导入 `mwrc.hotreload`。重载器会在它自己认为合适的时机重建你的模块，直接对着它说话等于和它抢时序。
- 不碰任何以 `_` 开头的名字：不导入带下划线前缀的子模块，也不读带下划线前缀的属性。下划线就是"这里没有承诺"。

这三条不是风格建议。绕过门面写出来的插件在下一次内部重构时会静默失效，而失效点通常离改动点很远。

需要的能力门面上没有，说明门面缺一个名字，而不是说明你该绕过它。

## 事件名

内置事件有四个；最后一行是两个网关生命周期事件，不走上行信件，列在这里一并说明：

| 事件 | `data` 里的字段 | 什么时候发 |
| --- | --- | --- |
| `chat` | `uin`、`playername`、`message`、`msgtype` | 游戏里有人说了话 |
| `init` | `uin`（可选 `os`） | 客户端连上并报到 |
| `print` | `tag`、`level`、`message`（可选 `chunk`） | 游戏侧有输出 |
| `ListPlugins` | `plugins` | 客户端回报插件状态 |
| `client.connected` / `client.disconnected` | `peer` | 客户端连接建立 / 会话真正结束（被顶替的连接不发 `disconnected`）；不是上行信封，由网关在握手后与断线时发布 |

`print` 有一个要注意的地方：总线把**原始** `data` 交给订阅者，带 `chunk` 的分片不会被预先拼好。
拼装只发生在内置的那个日志处理器里——它按 `tag` 攒片、收齐才打一行。
插件自己订阅 `print` 时，拿到的是逐片的数据，要完整文本就得自己按 `chunk.index`/`chunk.total` 拼，或者干脆只处理不带 `chunk` 的那种。
分片的格式见 `docs/PROTOCOL.md`。

除此之外，任何 `type` 为字符串的信封都会以同名事件发布一次——客户端和插件约好的私有消息也走这条总线，插件因此可以收自己定义的上行消息。
这条总线另外还承载 `client.connected` 与 `client.disconnected` 两个生命周期事件（`data` 只有 `peer`），它们不属于上行信封，是网关在握手成功和连接断开时发布的本机事件。
这些私有类型不在 `docs/PROTOCOL.md` 的契约表里，schema 也不覆盖它们。

发给客户端也一样：`send("随便什么类型", {...})` 会原样编码下行，客户端按自己的规则分派。

## 清单

`manifest.json` 的字段是闭合的：出现未知键直接判这个插件无效，日志里写清是哪个字段。

| 字段 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `name` | 字符串 | 是 | — | 插件名，插件身份和 `/pm` 命令都用它。不能是空串或纯空白 |
| `type` | 字符串 | 否 | `"both"` | `"server"`、`"client"` 或 `"both"`。三个值之外直接拒绝 |
| `description` | 字符串 | 否 | `""` | 给人看的一句话 |
| `version` | 字符串 | 否 | `"1.0.0"` | 插件自己的版本 |
| `author` | 字符串 | 否 | `""` | 作者 |
| `dependencies` | 字符串数组 | 否 | `[]` | 依赖的插件名 |
| `enabled` | 布尔 | 否 | `true` | 初始启用状态；本地覆盖优先，见下一节 |
| `min_mwrc_version` | 字符串 | 否 | `""` | 要求的最低核心版本；空串表示不限制 |
| `permissions` | 字符串数组 | 否 | `[]` | 声明需要的权限；闭合枚举：`fs.read`、`fs.write`、`commands.override`、`network`、`game.write` |
| `entry` | 字符串 | 否 | `"server.py"` | 文件夹里要加载的 Python 文件，可带类名 |

`entry` 有两种写法：

- `"plugin.py"` —— 加载这个文件，取其中第一个 `BasePlugin` 子类（优先模块内定义的，其次是导入进来的）。
- `"plugin.py:MyPlugin"` —— 加载这个文件，实例化名为 `MyPlugin` 的类。这个类必须是 `BasePlugin` 的子类，也不能就是 `BasePlugin` 自己。
  冒号左边是**带扩展名的完整文件名**，不是模块名：`"plugin:MyPlugin"` 会让加载器去找一个叫 `plugin` 的文件然后发现它不存在。

`entry` 只允许是文件夹内的文件名，带 `/`、`\` 或者是 `.`、`..` 都会被拒，所以插件不能借它跳到目录之外。
当 `type` 是 `server` 或 `both` 时，这个文件必须真实存在，缺失会让清单解析失败。

插件名和文件夹名不要求相同：加载器以清单里的 `name` 为键。两者不一致时不报错，但 `/pm <cmd> <name>` 要用清单名，日志里出现的也是清单名。

`min_mwrc_version` 的比较按数字段做，`"2.10"` 比 `"2.9"` 大（不是字符串比较）。
版本不够时插件不加载，日志写 `plugin <name> requires mwrc >= <x>, this is <y>`。

依赖按拓扑排序决定加载顺序，成环、依赖自己、依赖不存在的名字都会在这一步被发现。
发现之后加载器记一条错误日志，退回按目录顺序加载，而不是整批中止——一个坏依赖不该让其他插件全部不启动。

单文件插件也支持：直接放一个 `<名字>.py` 在 `plugin_dir` 下，等价于一个 `type: "server"`、`entry` 就是该文件、没有任何依赖的插件。

同名冲突要小心：如果 `plugin_dir/A/` 和 `plugin_dir/A.py` 同时存在，**文件夹那个赢**，同名的单文件被忽略。
忽略不是无声的：扫描时对被盖住的单文件记一条 WARN，日志里同时点名两个（`flat plugin file A.py is shadowed by the folder plugin 'A'`）。
`docs/ARCHITECTURE.md` 写的也是这条：同名时文件夹优先。
一个插件名只放一处，是最省事的做法。

名字以 `.` 开头或后缀是 `.disabled` 的条目在扫描阶段就被跳过。

## 启用状态

启用状态不写回 `manifest.json`。它存在路径根下的 `pluginstate.json`：

```json
{
  "enabled": {
    "ChatRecorder": true,
    "miniworld-mcp": false
  }
}
```

规则：

- 文件里没有某个插件时，用清单里的 `enabled` 作为默认值。
- 每次启停都写这个文件（键按字母序，两空格缩进）：`/pm enable`、`/pm disable` 走的是同一条路径。
- 重载不写它。重载只是"卸载再加载"，并把加载前的启用状态照原样应用回去，不产生新的本地覆盖。
- 文件读不出来（坏 JSON、权限问题）只打一条警告，当作空表继续跑，不会因此拒绝启动。
- 插件仓库因此保持干净：本地启停不会改动任何被跟踪的文件。

`type` 为 `client` 或 `both` 的插件，客户端那一半通过 `LoadPlugin` 消息投递，服务端只看清单决定发不发，不做语法校验。

## 加载、重载与失败

启动时逐个扫描、解析清单、排序、加载，任何单个插件失败只影响它自己。

热重载监听 `plugin_dir`，按插件合并一次文件保存里的事件（窗口默认 500 毫秒，由 `hotreload_debounce_ms` 配置），重载是"先卸载再加载"：
清掉旧订阅、调用 `on_disable` 和 `on_unload`，然后走一遍单插件加载流程，并保持原来的启用状态。
文件存在性按事件处理时的磁盘状态判断：编辑器原子保存产生的 deleted+added 事件只会重载，不会把插件卸掉；只改服务端代码不会重载客户端那一半。

这条路径有个已知的边角：如果新版本加载失败，插件就是彻底没了，不会退回旧版本。改完先看日志再继续。

几种失败的样子：

| 现象 | 日志 |
| --- | --- |
| 清单 JSON 语法错 | `skipping plugin folder <name>: <原因>` |
| 清单有未知字段 | `skipping plugin folder <name>: Extra inputs are not permitted (field '<键>')` |
| `entry` 指向的文件不存在 | `skipping plugin folder <name>: entry '<文件>' does not exist` |
| 文件里没有 `BasePlugin` 子类 | `failed to load plugin <name>: no BasePlugin subclass in <文件>; set 'entry' to name one` |
| 导入时抛异常 | `failed to load plugin <name>: <文件> raised <类型>: <消息>` |
| `on_enable` 抛异常 | `plugin <name>.on_enable failed` + traceback；插件不入 `loaded`，启用状态也不落盘 |
| 需要更新的核心版本 | `failed to load plugin <name>: plugin <name> requires mwrc >= <x>, this is <y>` |

## 线程与事件循环

服务端只有一个事件循环，它拥有 WebSocket 的读写、总线的调度、热重载的监听和终端输入。
插件可能在任何线程里被调用——热重载的监听不在主线程里——所以别在自己代码里调 `asyncio.get_running_loop()`，那个函数在非协程上下文里会直接抛。

要做"从别的线程把工作交回主循环"这件事，用 `host_loop()`：

```python
import asyncio

from mwrc.api import host_loop, logger


def from_a_worker_thread() -> None:
    future = asyncio.run_coroutine_threadsafe(do_async_thing(), host_loop())
    future.add_done_callback(lambda f: logger.info(f"done: {f.exception()}"))
```

总线已经替你处理了跨线程发布：从非宿主线程 `publish` 时，它把回调排回宿主循环，协程处理器同样在宿主循环上被调度。
所以订阅来的回调里不需要再判断自己在哪个线程。

`send` 是协程，只能在协程里 `await`；在同步回调里要发消息，就用上面那条 `run_coroutine_threadsafe`。
