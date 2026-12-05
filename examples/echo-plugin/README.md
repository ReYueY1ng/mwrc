# EchoPlugin：能跑通一次往返的最小插件

一个 `type: "both"` 的完整示例：服务端订阅聊天，下发一条私有消息，客户端处理后回一条，服务端记日志。
它不带任何游戏逻辑，只演示插件契约本身。

```
游戏聊天 ──chat──▶ server.py ──EchoRequest──▶ client.lua ──EchoReply──▶ server.py ──▶ 日志
```

## 怎么启用

`manifest.json` 里 `"enabled": false` 是刻意的，仓库里不会有插件默认就跑起来。把目录复制到 `plugin_dir`
（默认仓库根的 `plugins/`），再把 `enabled` 改成 `true`：

```bash
cp -r examples/echo-plugin plugins/EchoPlugin
# 编辑 plugins/EchoPlugin/manifest.json，把 "enabled": false 改成 true
uv run mwrc
```

服务端已经在跑、不想重启，就在控制台里 `/pm enable EchoPlugin`，紧接着 `/pm load EchoPlugin`：
启动时 `discover()` 已经跳过禁用的插件，光 enable 不会把它装回内存。

## 日志里看什么

启动时这一行是契约，模板逐字是 `loaded plugin <name> (entry=<file>, subs=<N>)`：

```
loaded plugin EchoPlugin (entry=server.py, subs=2)
```

`subs=2` 是 `chat` 和 `EchoReply` 两条订阅，少一条就是订阅没生效。游戏里说一句话之后依次出现三行：

```
[EchoPlugin] chat from Ada: hello
[EchoPlugin] client echoed 'hello'
[EchoPlugin] client dumped the table as {...}
```

`/pm disable EchoPlugin` 之后这条线索断掉：再说话没有任何 `[EchoPlugin]` 输出，也不会有 `subs_left` 警告。

## 用了哪些 API，为什么

服务端只用 `mwrc.api` 门面上的名字：`BasePlugin`、`subscribe`/`unsubscribe`、`send_remote_event`、
`client_connected`、`logger`。它们才有兼容承诺；`mwrc.server`、`mwrc.hotreload` 这类内部模块随时会变，
插件碰一次就在下次重构里静默失效。所以：订阅放 `on_enable`（禁用的插件不该占着订阅），`on_disable` 里逐个
`unsubscribe`，发送前用 `client_connected()` 探一下而不是让 `send_remote_event` 抛异常。
客户端半边用 `MWRCClient.eventMgr:addEvent` 接 `EchoRequest`，`MWRCClient.sendRemoteEvent` 回包，
`MWRCClient.dump` 把一张表序列化进回包。

## 消息长什么样

信封照 `docs/PROTOCOL.md`，不要自己发明字段。下行是 `{"protocol": 1, "type": "showmsg", "data": {"message": "hello"}}`，
上行 `chat` 的 `data` 就是协议表里那几个字段：

```json
{"protocol": 1, "type": "chat", "data": {"uin": 10001, "playername": "Ada", "message": "hi", "msgtype": 0}}
```

`EchoRequest`/`EchoReply` 是插件私有类型，协议文档原话是插件可以发自己的消息类型、`data` 由两边自己约定。
`sendRemoteEvent(name, data)` 已经替你包好信封：`data` 原样放进 `data` 键，`type` 用 `name`，线上是
`{"type": "EchoReply", "data": {...}}`。所以回包直接写成 `sendRemoteEvent(ReplyType, { echo = ... })`，
不要自己再包一层 `data`，那会变成两层嵌套、服务端收到的是 `{"data": {...}}` 而不是你想要的字段。
以前客户端发扁平帧时，私有类型平铺成 `{"echo": ..., "type": "EchoReply"}` 会被判 `BAD_MESSAGE` 丢掉，所以
旧写法是手动包 `data`；现在那个坑已经没有了。
