# 协议

这一篇是游戏内客户端和服务端之间的线路契约。
说到"消息"时，指的是 WebSocket 上的一条 JSON；说到"信封"时，指的是承载消息的那层固定字段。
机器可读的那一份在 `docs/messages.schema.json`（JSON Schema draft 2020-12），它的字段集由 `tests/unit/test_protocol_docs.py` 与 `mwrc/protocol.py` 的 pydantic 模型逐项比对，两边不可能悄悄走散。
配置项见 `docs/CONFIG.md`，插件契约见 `docs/PLUGIN_API.md`。

## 传输

一条 WebSocket 连接，服务端监听 `ws://<host>:<port>`，默认 `ws://127.0.0.1:11455`。
两个方向都发 JSON 文本帧，没有二进制帧，没有子协议，没有 HTTP 轮询。

一帧里可以放一条信封，也可以放一个信封数组：

```json
[
  {"protocol": 1, "type": "chat", "data": {"uin": 10001, "playername": "Ada", "message": "hi", "msgtype": 0}},
  {"protocol": 1, "type": "print", "data": {"tag": "Print", "level": "info", "message": "2"}}
]
```

数组是攒批用的：客户端把队列里的消息拼成一个数组发出去，服务端逐条解码、逐条路由。
单条出错不会连坐同一批里的其他条。

一帧的最大字节数由 `max_message_bytes` 限制（默认 `1048576`）。
超限的帧在 WebSocket 层就被拒，连接随之中断，不会有错误信封——这一层还没轮到协议说话。

带 `Origin` 头的握手：回环来源（主机为 `127.0.0.0/8`、`::1` 或 `localhost`，也就是游戏客户端实际发的那种）和不带 `Origin` 的握手始终放行，其余非回环来源必须落在 `allowed_origins` 白名单里，否则在握手完成之前就被回 403。
细节在 `docs/CONFIG.md`。

## 信封

四条消息，固定四个字段：

| 字段 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `protocol` | 整数 | 否 | `1` | 协议版本。服务端只接受 `1`，见下一节 |
| `type` | 字符串 | 是 | — | 消息类型，决定 `data` 怎么解释。空字符串和纯空白都被拒 |
| `id` | 字符串 | 否 | 无 | 关联用。为 `null` 时编码阶段直接省略这个键 |
| `data` | 对象 | 否 | `{}` | 载荷。字段集由 `type` 决定 |

```json
{"protocol": 1, "type": "showmsg", "data": {"message": "hello"}}
```

四条规则：

1. 信封这一层是闭合的。出现第四个键（拼错的 `proto`、多余的 `surprise`）就是坏消息，不是被忽略。
2. `id` 缺省时服务端编不回去：`encode` 用 `exclude_none=True`，所以线上永远看不到 `"id": null`。
3. `data` 内部不校验。服务端只按 `type` 把整个 `data` 交给订阅者，多的字段原样带过去。
4. 编码用 UTF-8，`ensure_ascii=False`，中文按原字符出行，不转 `\uXXXX`。

## 扁平帧（兼容形态）

当前随仓库发布的客户端（`client/Main.lua`）里，内置的 `init`、`chat`、`print`、`ListPlugins` 仍然是**扁平帧**，不是信封：`type` 和载荷字段平铺在同一层，没有 `data`。插件事件不走这条路：`MWRCClient.sendRemoteEvent` 发的就是信封，私有类型因此不需要出现在下面这个白名单里。

```json
{"type": "chat", "uin": 10001, "playername": "Ada", "message": "hi", "msgtype": 0}
```

服务端认这种帧，条件是三个同时成立：

1. 这个 JSON 对象里**没有** `data` 键。
2. `type` 是 `init`、`chat`、`print`、`ListPlugins`、`hello` 之一。
3. 它作为一整条消息出现（批内元素或单帧都算）。

满足时服务端把它折成信封：`type` 保留，其余非信封字段（`protocol`、`id` 之外的）整体收进 `data`。上面那帧等价于：

```json
{"type": "chat", "data": {"uin": 10001, "playername": "Ada", "message": "hi", "msgtype": 0}}
```

三条不成立时不做折叠，按信封严格校验——所以 `{"type": "mystery", "thing": 1}` 是多了一个未知键，判 `BAD_MESSAGE`，而不是被折成 `{"type": "mystery", "data": {"thing": 1}}}`。

这条路径的存在只有一个原因：内置消息还没改成信封。新代码一律发信封；折叠只在服务端一侧，客户端不需要知道它。
`tests/unit/test_protocol_docs.py` 不覆盖折叠逻辑（它属于 `mwrc/server.py`，不是 `mwrc/protocol.py`），折叠的回归测试在 `tests/integration/test_server_frames.py`。

## 版本

`mwrc/protocol.py` 里 `PROTOCOL_VERSION = 1`。配置文件里的 `protocol_version` 只用于 `doctor` 的自检提示，握手校验用的始终是代码里的常量 `PROTOCOL_VERSION`。
它同时约束握手和握手之后——不是只在连上的那一刻查一次。

任何一个信封的 `protocol` 不等于 `1`，服务端就发一条错误信封再关闭：

```text
{"protocol": 1, "type": "error", "data": {"code": "PROTOCOL_MISMATCH", "message": "protocol 1 required; client sent 2"}}
```

关闭码 `1000`，关闭原因逐字是 `protocol mismatch`。
错误消息的模板逐字是 `protocol <要求值> required; client sent <发来的值>`，两个数字之间没有别的字。

握手阶段版本不符，走的是同一条路径，只是发生在 `hello_ok` 之前。
握手之后版本不符，正在处理的那一帧被丢弃，连接直接关闭，后续帧不再处理。

## 握手

连接建好之后，客户端的第一帧必须是 `hello`，而且必须在 **10 秒** 内送到（`HANDSHAKE_TIMEOUT_SECONDS`）。
服务端在这 10 秒里等第一帧，等到之前不认这个连接，也不给它发任何东西。

时序：

1. 客户端连上 `ws://<host>:<port>`。
2. 客户端发 `hello`，`data.token` 放共享密钥，信封的 `protocol` 放版本。
3. 服务端取 `config.json` 里的 `token`，用定长比较（`hmac.compare_digest`，先按 UTF-8 编码成字节，所以非 ASCII 的 token 也能比对而不是报错）校验。
4. 校验通过，服务端回 `hello_ok`，`data.protocol` 回填当前版本。
5. 收到 `hello_ok` 之后，客户端才开始发 `init`、`chat`、`print` 这些业务消息。

`hello` 本身：

```json
{"protocol": 1, "type": "hello", "data": {"token": "<config.json 里的 token>"}}
```

`hello_ok`：

```json
{"protocol": 1, "type": "hello_ok", "data": {"protocol": 1}}
```

握手阶段每一种失败都有确定的回应，没有"再试一次"的中间态：

| 情况 | 服务端的动作 | 客户端看到什么 |
| --- | --- | --- |
| 10 秒内没有第一帧 | 直接关闭，不发信封 | 关闭原因 `bad token` |
| 第一帧不是合法 JSON 或不是合法信封 | 发 `BAD_TOKEN` 错误信封，关闭 | `token missing or invalid`，原因 `bad token` |
| 第一帧是别的合法类型（例如 `chat`） | 发 `BAD_TOKEN` 错误信封，关闭 | `token missing or invalid`，原因 `bad token` |
| `protocol` 不是 `1` | 发 `PROTOCOL_MISMATCH` 错误信封，关闭 | `protocol 1 required; client sent <n>`，原因 `protocol mismatch` |
| `data.token` 不是字符串 | 发 `BAD_TOKEN` 错误信封，关闭 | `token missing or invalid`，原因 `bad token` |
| `data.token` 与配置不一致 | 发 `BAD_TOKEN` 错误信封，关闭 | `token missing or invalid`，原因 `bad token` |

token 不对时的两条线上字节，逐字如此：

```text
{"protocol": 1, "type": "error", "data": {"code": "BAD_TOKEN", "message": "token missing or invalid"}}
```

```text
关闭码 1000，关闭原因 "bad token"
```

错误消息只说"缺了或不对"，不说"你发的是哪个、正确的是哪个"——这类回显等于给爆破做确认。
服务端日志里也只写一行 `presented a bad token`，不写收到的值。

**空 token 的例外**：`config.json` 里 `token` 是空字符串时，服务端接受任何 `hello`，不比对。
这只在显式允许无 token 启动的模式下才可能发生，默认配置不允许，见 `docs/CONFIG.md`。

同一个时刻只有一个客户端。第二个客户端握手成功时，旧的连接被关闭，关闭原因 `superseded`，上下文里的活动连接换成新的。
插件因此永远不需要处理"两个游戏同时在说话"。

`hello` 的 `data` 里可以带一个 `"probe": true`。`mwrc doctor` 就是这么探活的：服务端照样校验 token 和版本、回 `hello_ok`，
然后以原因 `probe` 关闭，**不**把这条连接设成活动客户端。所以在线游戏不会被一次 `doctor` 顶掉。

服务端正常退出时主动关闭活动连接，关闭原因 `server shutting down`。

## 消息一览

`data` 列只列代码真正会读的字段，其余字段会被原样带过。

| 方向 | 类型 | `data` 的字段 | 说明 |
| --- | --- | --- | --- |
| 上行 | `hello` | `token` | 握手第一条，见上一节 |
| 上行 | `init` | `uin`（可选 `os`） | 客户端就绪。服务端借此打日志、按需下发客户端插件 |
| 上行 | `chat` | `uin`、`playername`、`message`、`msgtype` | 游戏里的聊天 |
| 上行 | `print` | `tag`、`level`、`message`（可选 `chunk`） | 游戏侧输出，长文本分片发 |
| 上行 | `ListPlugins` | `plugins` | 客户端侧插件状态回应 |
| 下行 | `hello_ok` | `protocol` | 握手通过 |
| 下行 | `error` | `code`、`message` | 见"错误码" |
| 下行 | `loadstring` | `message`、`noprint` | 在游戏里执行一段 Lua |
| 下行 | `showmsg` | `message` | 在游戏聊天框里显示一条提示 |
| 下行 | `payload_hint` | `bytes` | 大帧前提示，客户端据此提前提高 `LuaWebSockettick` 频次 |
| 下行 | `ListPlugins` | 无（`data` 为空对象） | 请求客户端回报插件状态 |
| 下行 | `LoadPlugin` | `name`、`scriptstr`、`plugin_path` | 投递一个客户端插件 |
| 下行 | `UnloadPlugin` | `name` | 卸载客户端插件 |
| 下行 | `EnablePlugin` | `name` | 启用客户端插件 |
| 下行 | `DisablePlugin` | `name` | 禁用客户端插件 |

上下行是两条独立的通道，同一时刻可以都有消息。
下面每个类型配一条能直接对照的例子；例子就是 schema 的验收样本。

## 上行消息

### `hello`

见"握手"。只在握手阶段有意义：握手之后连接已经进了读循环，再发一次 `hello` 不会被拒，也不会被特殊处理——它作为一个没有订阅者的事件类型发布出去，什么也不发生，连接继续。

### `init`

客户端连上并拿到 `hello_ok` 之后发第一条业务消息。
`uin` 是账号标识，`os` 可选，用来判断客户端是不是 Windows，从而决定文件路径前缀。

```json
{"protocol": 1, "type": "init", "data": {"uin": 10001, "os": "windows"}}
```

服务端处理这条消息时会顺手把服务端侧配置好的客户端插件全部下发，所以插件加载不需要额外一条命令。

### `chat`

```json
{"protocol": 1, "type": "chat", "data": {"uin": 10001, "playername": "Ada", "message": "hi", "msgtype": 0}}
```

`msgtype` 决定服务端那行日志怎么排：`1` 是系统消息，`3` 是好友消息，其余当普通玩家消息。
`uin` 为 `0` 也按系统消息处理。
服务端只写日志、发布事件，不回任何东西——这是单向消息。

### `print`

```json
{"protocol": 1, "type": "print", "data": {"tag": "Print", "level": "info", "message": "2"}}
```

`tag` 是来源标签，客户端默认 `Print`，插件用自己的名字。
`level` 大小写不敏感，服务端归一成 loguru 的级别名（`TRACE`、`DEBUG`、`INFO`、`SUCCESS`、`WARNING`、`ERROR`、`CRITICAL`），认不出的值按 `INFO` 处理。

### `ListPlugins`

客户端的回应，`plugins` 是"插件名 → 是否启用"的表：

```json
{"protocol": 1, "type": "ListPlugins", "data": {"plugins": {"Echo": true, "Sneaky": false}}}
```

服务端把整张表存进上下文并打一行日志。
这条只在下行发过 `ListPlugins` 请求之后才会有意义，但它本身是单向的，不需要回执。

## 下行消息

### `loadstring`

```json
{"protocol": 1, "type": "loadstring", "data": {"message": "return 1 + 1", "noprint": false}}
```

客户端用原生加载器编译 `message` 并执行。
`noprint` 为 `true` 时执行结果不回传；为 `false`（或缺省）时，客户端把结果用序列化器 dump 成文本，再用一条 `print` 送回服务端。
编译失败也走 `print`，内容是 `{false, 错误信息}` 的 dump。

`/say` 也是用这条消息实现的：它下发的是一段 `return ClientCurGame:sendChat("...")`，并把 `noprint` 设为 `true`。

### `showmsg`

```json
{"protocol": 1, "type": "showmsg", "data": {"message": "hello"}}
```

客户端把它塞进游戏聊天框，等价于一条本地提示。不回任何东西。

### `payload_hint`

服务端准备发送一条编码后不小于 8192 字节的信封（或客户端插件批次）时，会在真正的大帧之前先发这一条小信封：

```json
{"protocol": 1, "type": "payload_hint", "data": {"bytes": 640215}}
```

`bytes` 是随后那条真实帧的 UTF-8 字节数。真实帧的格式和内容不变，紧跟在提示之后发送。
客户端收到提示后只提前进入补帧加速窗口，不改变消息处理；不认识的旧客户端会把它当成无订阅者的事件忽略，不影响后面的大帧。

### `ListPlugins`

请求，`data` 是空对象：

```json
{"protocol": 1, "type": "ListPlugins", "data": {}}
```

客户端收到后把插件状态用同名的上行消息回过来。

### `LoadPlugin`

```json
{"protocol": 1, "type": "LoadPlugin", "data": {"name": "Echo", "scriptstr": "local M = {} function M:OnLoad() end return M", "plugin_path": "Z:/plugins/Echo"}}
```

`scriptstr` 是 `.lua` 文件的原文，服务端不做语法校验——写错了只会在游戏侧报错，并通过 `print` 回来。
`plugin_path` 是客户端侧看到的插件目录，用来给插件定位自己的资源；Windows 客户端配 Linux 服务端时，服务端会补一个盘符前缀。

### `UnloadPlugin` / `EnablePlugin` / `DisablePlugin`

三条同构，都只带一个 `name`：

```json
{"protocol": 1, "type": "UnloadPlugin", "data": {"name": "Echo"}}
```

```json
{"protocol": 1, "type": "EnablePlugin", "data": {"name": "Echo"}}
```

```json
{"protocol": 1, "type": "DisablePlugin", "data": {"name": "Echo"}}
```

客户端侧的生命周期是 `OnLoad`、`OnEnable`、`OnDisable`、`OnUnload`，名字和旧客户端一致。
这三条都不需要回执；结果通过 `print` 回到服务端控制台。

## 分片 print

游戏侧的输出可能很长，一条 `print` 装不下时，客户端把它切成多片，每片带一个 `chunk`：

```json
{"protocol": 1, "type": "print", "data": {"tag": "Print", "level": "info", "message": "第一段", "chunk": {"index": 0, "total": 2}}}
```

```json
{"protocol": 1, "type": "print", "data": {"tag": "Print", "level": "info", "message": "第二段", "chunk": {"index": 1, "total": 2}}}
```

规则：

- 同一个 `tag` 的分片归到一组，按 `index` 落位。`index` 从 `0` 开始；如果发送方从 `1` 开始，服务端也能识别整套索引后按序拼接。
- 收齐 `total` 片才拼成一条完整文本、打一行日志；在此之前什么也不输出。
- 分片可以跨帧、跨批次到达，服务端按 `tag` 记住中间状态。
- 不带 `chunk` 的 `print` 就是一条完整文本，和只有一片的情况等价；同 `tag` 的未完成分片会被清掉。
- `index` / `total` 不是整数、或索引与 `total` 对不上时，这一片被丢弃并记一条 WARNING，不会抛异常，也不影响同批其他帧。
- 一个未收齐的 `tag` 默认 60 秒后过期，避免永久占用内存。

## 错误信封

错误统一用 `type` 为 `error` 的信封，`data` 只有两个字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `code` | 字符串 | 下面那张闭合表里的一个值 |
| `message` | 字符串 | 给人看的一句话，不含密钥 |

```json
{"protocol": 1, "type": "error", "data": {"code": "BAD_MESSAGE", "message": "invalid field type: Input should be a valid string"}}
```

错误信封目前不带 `id`。客户端不要指望用它来对上是哪一条请求错了——出错的帧已经被丢弃，能对上的是 `code`。

## 错误码

这张表是闭合的，`mwrc/protocol.py` 的 `ErrorCode` 枚举就是它，单元测试按集合相等逐项比对。

| 码 | 何时出现 | 连接还在吗 |
| --- | --- | --- |
| `PROTOCOL_MISMATCH` | 任一信封的 `protocol` 不是 `1` | 否，发完就关，原因 `protocol mismatch` |
| `BAD_TOKEN` | 握手阶段第一帧不是合法 `hello`，或 token 不对 | 否，发完就关，原因 `bad token` |
| `BAD_MESSAGE` | 握手之后某一帧解不成信封（坏 JSON、`type` 不是字符串、多了键） | 是。只丢这一帧，同一批里后面的帧照常处理 |
| `RAW_LOADER_MISSING` | 保留：注入器没有发布原生 `MWRC.loadstring` 时的语义 | 保留，当前代码不发这条 |
| `CLIENT_DISCONNECTED` | 保留：往一个没有客户端的会话发消息时的语义 | 保留。当前代码不发这条，而是本地抛 `ClientNotConnectedError` |

最后两条在枚举里，但当前代码从不发出。写客户端时按"可能出现"处理，不要假设它们不会来；
也别把它们当成会在某个已知条件下出现的码——它们现在没有触发路径。

`BAD_MESSAGE` 是唯一一条"报了错但连接继续"的。这条设计是刻意的：一条拼错的消息不该让整局游戏掉线。

## 关闭原因

关闭码统一是 `1000`，区分靠原因字符串。客户端按整串比较，不要按前缀匹配。

| 原因 | 触发 |
| --- | --- |
| `bad token` | 握手失败：超时、第一帧不合法、第一帧不是 `hello`、token 不对 |
| `protocol mismatch` | 版本不是 `1`，握手阶段和之后都可能 |
| `superseded` | 另一个客户端连上来了，这条被顶掉 |
| `probe` | 一条 `probe: true` 的 `hello` 完成了校验；服务端回完 `hello_ok` 就关，不占客户端位 |
| `server shutting down` | 服务端正常退出 |

握手失败时"错误信封 + 关闭"是两步：先收到 `error`，再收到关闭帧。
只看到关闭帧没看到 `error`，说明是 10 秒超时那条路径，服务端没话可说。

## 扩展消息

信封不限制 `type` 的取值，插件可以用 `mwrc.api.send` 发自己的消息类型，`data` 由插件和客户端自己约定。
这些类型不进 schema 的 `oneOf`——它描述的是上面那张闭合表，不是把 `type` 锁死。

其中两条是核心自己用的，形态固定：

- `dump_to_file`（下行）：`data` 为 `{"expr", "path", "max_depth"}`，由 `/dump <expr> --file <path>` 发出。客户端求值、写文件，然后回一条 `dump_result`。
- `dump_result`（上行）：`data` 为 `{"ok", "path", "bytes"}` 或 `{"ok": false, "path", "err"}`。服务端据此在控制台写出字节数或错误。

`/dump <expr>` 不带 `--file` 时走的是 `loadstring`：下发的 chunk 求值后调用 `MWRCClient.send_dump(value, opts)`，
客户端把值序列化并通过 `print`（`tag` 为 `dump`）发回；超过 4000 字节的结果按 `chunk` 分片，服务端按普通 `print` 拼装。

## schema 与文档的关系

`docs/messages.schema.json` 是这张契约的机器可读副本：draft 2020-12，`oneOf` 的每一条对应上面消息一览里的一行。

它由测试和三处对齐，任何一处的改动都会让测试红：

1. 文档里的每个例子都能被 `mwrc.protocol.Envelope` 接受，并原样编解码回去。
2. 文档里所有例子的类型集合，等于 schema `oneOf` 各分支的 `const` 集合，也等于消息一览那张表的类型列。
3. schema 信封层的 `properties` 与 `required`，分别等于 `Envelope` 的字段名集合与"没有默认值的字段"集合。

schema 只收契约、不收策略：`protocol` 声明为整数而不是 `const: 1`，因为"必须等于 1"是服务端的检查，不是信封模型本身的形状；把策略写进 schema 会让一份真实存在的线上帧（版本不符的那一帧）看起来不合法。
`data` 的 `additionalProperties` 是 `true`，原因同上：服务端不校验 `data` 内部，schema 也不该假装它在校验。
信封层的 `additionalProperties` 是 `false`，因为这一层服务端确实在拒。
