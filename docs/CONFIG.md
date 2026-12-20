# 配置

服务端第一次启动时，会在运行根目录生成 `config.json` 并写满默认值，同时补上一个随机 token。之后的所有改动都落在这个文件里。

## 运行根目录

配置、日志、插件目录和 `pluginstate.json` 都相对同一个根目录解析：

- 从源码仓库运行（包括 `pip install -e .`，或直接 `python -m mwrc.cli`）时，根目录是仓库根；
- `pip install` / `pipx install` 之后，根目录是平台数据目录：
  - Linux：`$XDG_DATA_HOME/mwrc`，未设置时 `~/.local/share/mwrc`
  - macOS：`~/Library/Application Support/mwrc`
  - Windows：`%APPDATA%\mwrc`

判断依据是包旁边有没有 `pyproject.toml` 和 `client/Main.lua`。wheel 只包含 `mwrc/`，所以安装后不会误判成仓库。
`mwrc doctor` 输出的第一行就是当前使用的配置文件路径，用它可以确认根目录。

如果之前用仓库模式生成过 `config.json`，改用普通 `pip install` 后默认不再读它；用 `MWRC_CONFIG` 指向旧文件即可沿用，或者用 `pip install -e .` 保持仓库根布局。

`config.example.json` 是同一组字段的模板，token 留空，可以拿来对照。不要把它直接复制成 `config.json`：那样会得到一个空 token，首启的打印也就不会发生，你只能事后用 `mwrc doctor --show-token` 补看。

用 `--config <路径>` 或环境变量 `MWRC_CONFIG` 可以指向别的配置文件。所有键都是严格的：出现未知键时启动报错，错误信息会带上文件名和行号。

| 键 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `host` | 字符串 | `"127.0.0.1"` | WebSocket 监听地址。默认只听回环，改成对外地址需要自己承担暴露风险 |
| `port` | 整数 | `11455` | WebSocket 监听端口。被占用时换一个，注入器的 `--port` 要跟着改 |
| `token` | 字符串 | `""` | 连接校验用的共享密钥。首启自动生成 43 个字符并写入本文件，同时打印一次 |
| `allowed_origins` | 字符串数组 | `[]` | 额外允许的**非回环** `Origin` 白名单。回环 `Origin`（`127.0.0.0/8`、`::1`、`localhost`）始终放行，不带 `Origin` 的握手也放行；其余来源只有在列表里才通过 |
| `allow_unauthenticated_loopback` | 布尔 | `false` | 仅当它为 `true` 且监听地址是回环时，token 为空也允许启动。默认关闭 |
| `max_message_bytes` | 整数 | `1048576` | 单条 WebSocket 消息的最大字节数，超出会被拒绝 |
| `log_rotation` | 字符串 | `"10 MB"` | 日志文件轮转阈值，直接传给 loguru 的 `rotation` |
| `log_retention` | 字符串 | `"14 days"` | 轮转后日志的保留时长，直接传给 loguru 的 `retention` |
| `log_to_file` | 布尔 | `true` | 是否写日志文件；设为 `false` 时只输出到终端 |
| `log_level` | 字符串 | `"INFO"` | 日志级别，可取 `TRACE`、`DEBUG`、`INFO`、`SUCCESS`、`WARNING`、`ERROR`、`CRITICAL` |
| `log_dir` | 字符串 | `""` | 日志目录，相对路径按运行根目录解析；空串表示 `<root>/logs`。`MWRC_LOG_DIR` 优先于这个键 |
| `log_format` | 字符串 | 见默认格式 | 传给 loguru 的 `format` 模板 |
| `plugin_dir` | 字符串 | `""` | 插件目录，相对路径按运行根目录解析；空串表示 `<root>/plugins`。`MWRC_PLUGIN_DIR` 优先于这个键 |
| `client_path_prefix` | 字符串 | `""` | 客户端插件 `plugin_path` 的路径前缀；留空时 Windows 客户端连到 Linux 服务端会自动补 `Z:/` |
| `hotreload_enabled` | 布尔 | `true` | 是否监听插件目录做自动重载。`--no-hotreload` 可临时关闭 |
| `hotreload_debounce_ms` | 整数 | `500` | 文件改动合并窗口（毫秒），传给 watchfiles 的 `debounce`；`0` 表示不等待 |
| `protocol_version` | 整数 | `1` | 协议版本提示。握手校验用的是代码里的 `PROTOCOL_VERSION`；这个键只在 `doctor` 自检里比对，不一致时 `doctor` 退出 1 |

## 环境变量

| 变量 | 作用 |
| --- | --- |
| `MWRC_CONFIG` | 指定配置文件路径，等价于 `--config` |
| `MWRC_LOG_DIR` | 指定日志目录，覆盖 `config.json` 里的 `log_dir` 和运行根目录下的 `logs/` |
| `MWRC_PLUGIN_DIR` | 指定插件目录，覆盖 `config.json` 里的 `plugin_dir` 和运行根目录下的 `plugins/`。目录不存在时会在启动时创建并打一条警告 |

相对路径的环境变量和配置值都按运行根目录解析；`--config` 的相对路径按当前工作目录解析。

命令行参数优先于环境变量，环境变量优先于 `config.json` 里的值。`log_to_file`、`log_level`、`log_dir`、`log_format`、`plugin_dir`、`client_path_prefix`、`hotreload_enabled`、`hotreload_debounce_ms` 都可以直接写进 `config.json`，不再只靠环境变量。

## 关于 token

`token` 是本文件里唯一需要保密的值。日志、`mwrc doctor` 的默认输出都只显示前 4 个字符；完整值只有两个出口：首启时控制台的那一次打印，以及 `mwrc doctor --show-token`。

生成的文件权限是 `0600`，只有当前用户能读。把它提交进版本库或者贴到聊天窗口里，就等于把这个本地服务端交给别人。

## 关于 Origin 白名单

`allowed_origins` 面向的是浏览器。网页里的脚本能发起 WebSocket 连接，带的是页面自己的 `Origin`，所以从外部站点发起的握手必须落在白名单里，否则在完成握手之前就被回 403。

但游戏里的原生客户端**不是**不带 `Origin` 的：引擎层的 `LuaWebSocketMgr` 每次都会发 `Origin: http://127.0.0.1:<端口>`。浏览器页面无法伪造这个值——`Origin` 由浏览器按页面自身的源填写，`evil.example` 的页面只能报 `https://evil.example`，报不出回环地址。因此回环 `Origin` 是真实客户端，服务端默认放行：主机为 `127.0.0.0/8`、`::1` 或 `localhost` 的 `Origin` 一律接受。判定方式是解析 `Origin` 里的主机名，不是看字符串前缀，所以 `http://127.0.0.1.evil.example` 这种伪装仍然被拒。

需要从某个本地网页工具（非回环地址）连进来时，把它的源写进列表，例如 `["http://192.168.1.10:3000"]`。列表留空时，仍然只有回环来源和不带 `Origin` 的握手能通过。
