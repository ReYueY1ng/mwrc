# 配置

服务端第一次启动时，会在仓库根目录生成 `config.json` 并写满默认值，同时补上一个随机 token。之后的所有改动都落在这个文件里。

`config.example.json` 是同一组字段的模板，token 留空，可以拿来对照。不要把它直接复制成 `config.json`：那样会得到一个空 token，首启的打印也就不会发生，你只能事后用 `uv run mwrc doctor --show-token` 补看。

用 `--config <路径>` 或环境变量 `MWRC_CONFIG` 可以指向别的配置文件。所有键都是严格的：出现未知键时启动报错，错误信息会带上文件名和行号。

| 键 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `host` | 字符串 | `"127.0.0.1"` | WebSocket 监听地址。默认只听回环，改成对外地址需要自己承担暴露风险 |
| `port` | 整数 | `11455` | WebSocket 监听端口。被占用时换一个，注入器的 `--port` 要跟着改 |
| `token` | 字符串 | `""` | 连接校验用的共享密钥。首启自动生成 43 个字符并写入本文件，同时打印一次 |
| `allowed_origins` | 字符串数组 | `[]` | 允许的浏览器 `Origin` 白名单。空数组表示拒绝一切带 `Origin` 头的握手；不带 `Origin` 的原生客户端始终放行 |
| `allow_unauthenticated_loopback` | 布尔 | `false` | 仅当它为 `true` 且监听地址是回环时，token 为空也允许启动。默认关闭 |
| `max_message_bytes` | 整数 | `1048576` | 单条 WebSocket 消息的最大字节数，超出会被拒绝 |
| `log_rotation` | 字符串 | `"10 MB"` | 日志文件轮转阈值，格式同 loguru 的 `rotation` |
| `log_retention` | 字符串 | `"14 days"` | 轮转后日志的保留时长，格式同 loguru 的 `retention` |
| `protocol_version` | 整数 | `1` | 协议版本。客户端版本不一致时握手被拒 |

## 环境变量

| 变量 | 作用 |
| --- | --- |
| `MWRC_CONFIG` | 指定配置文件路径，等价于 `--config` |
| `MWRC_LOG_DIR` | 指定日志目录，覆盖默认的 `logs/` |
| `MWRC_PLUGIN_DIR` | 指定插件目录，覆盖默认的 `plugins/`。目录不存在时会在启动时创建并打一条警告 |

命令行参数优先于环境变量，环境变量优先于 `config.json` 里的值。

## 关于 token

`token` 是本文件里唯一需要保密的值。日志、`mwrc doctor` 的默认输出都只显示前 4 个字符；完整值只有两个出口：首启时控制台的那一次打印，以及 `uv run mwrc doctor --show-token`。

生成的文件权限是 `0600`，只有当前用户能读。把它提交进版本库或者贴到聊天窗口里，就等于把这个本地服务端交给别人。

## 关于 Origin 白名单

`allowed_origins` 面向的是浏览器。网页里的脚本能发起 WebSocket 连接，所以带 `Origin` 头的握手必须落在白名单里，否则在完成握手之前就被回 403。原生 Lua 客户端不发 `Origin`，因此不受这条约束。

需要从某个本地网页工具连进来时，把它的源写进列表，例如 `["http://127.0.0.1:3000"]`。留空是最保守的状态。
